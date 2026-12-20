"""Fictional catalogue, explicit approvals and real restricted PostgreSQL retrieval."""

import importlib.util
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from test_ai_postgres import (  # noqa: F401
    databases,
    engine,
    inbound,
    provider,
    unit_vector,
    webhook_database,
)

from app.integrations.ai import MockEmbeddingProvider
from app.models.domain import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeRevision,
    Product,
    ProductVariant,
    StaffUser,
)
from app.services.ai_orchestration import process_message
from app.services.demo_catalogue import identifier, import_demo
from app.services.knowledge_lifecycle import create_revision, transition_revision
from app.services.knowledge_retrieval import ProductAwareRetriever, index_document
from app.services.product_catalog import approve_variant


@pytest.fixture
def catalogue(databases):  # noqa: F811
    runtime, admin = databases
    data = json.loads(Path("tests/fixtures/bristo_demo_catalogue.json").read_text())
    with Session(admin) as session, session.begin():
        actor = StaffUser(
            email="catalogue@example.invalid",
            display_name="FICTIONAL catalogue reviewer",
            is_test_data=True,
        )
        session.add(actor)
        session.flush()
        actor_id = actor.id
        import_demo(session, data, actor_id)
    with Session(admin) as session, session.begin():
        for product in session.scalars(select(Product)):
            product.status = "approved"
        session.flush()
        for variant in session.scalars(select(ProductVariant)):
            approve_variant(session, variant.id, actor_id)
    with Session(admin) as session, session.begin():
        revisions = import_demo(session, data, actor_id)
        assert revisions == import_demo(session, data, actor_id)
        assert len(session.scalars(select(ProductVariant)).all()) == 15
        assert all(v.is_test_data for v in session.scalars(select(ProductVariant)))
    return runtime, admin, data, actor_id


def publish_warranty(catalogue, sku):
    _, admin, _, actor = catalogue
    doc = identifier("document:" + sku + ":warranty")
    with Session(admin) as session, session.begin():
        revision = session.scalar(
            select(KnowledgeRevision).where(KnowledgeRevision.document_id == doc)
        )
        transition_revision(
            session, revision.id, actor, "in_review", "FICTIONAL test review"
        )
        transition_revision(
            session, revision.id, actor, "approved", "FICTIONAL test approval"
        )
        revision_id = revision.id
        bodies = session.scalars(
            select(KnowledgeChunk.content).where(
                KnowledgeChunk.revision_id == revision.id
            )
        ).all()
    index_document(
        admin, doc, MockEmbeddingProvider({body: unit_vector() for body in bodies})
    )
    with Session(admin) as session, session.begin():
        transition_revision(
            session, revision_id, actor, "published", "FICTIONAL test publication"
        )
    return revision_id


def retriever(catalogue, queries, **kwargs):
    return ProductAwareRetriever(
        catalogue[0],
        MockEmbeddingProvider({q: unit_vector() for q in queries}),
        market=kwargs.pop("market", "LK"),
        kinds={"warranty"},
        **kwargs,
    )


@pytest.mark.parametrize(
    "query,sku",
    [
        ("24cm nonstick frying pan warranty", "TEST-NF-24"),
        ("TEST-NF-24 warranty", "TEST-NF-24"),
        ("DEMO-FAMILY-NF 24cm warranty", "TEST-NF-24"),
        ("nonstick fry pan ekak 24cm warranty", "TEST-NF-24"),
        ("Ceramic frying pan 26cm warranty", "TEST-CF-26"),
    ],
)
def test_exact_variant_retrieval(catalogue, query, sku):
    for competing in ("TEST-NF-24", "TEST-NF-28", "TEST-CF-26"):
        publish_warranty(catalogue, competing)
    results = retriever(catalogue, [query]).search(query)
    assert results.sources and all(sku in s.content for s in results.sources)
    assert all(s.revision_id and s.manifest_hash for s in results.sources)


def test_correction_uses_new_size_with_family_context(catalogue):
    publish_warranty(catalogue, "TEST-NF-24")
    publish_warranty(catalogue, "TEST-NF-28")
    query = "Actually 28 cm. Warranty?"
    results = retriever(catalogue, [query]).search_context(["TEST-NF-24", query])
    assert results.sources and "TEST-NF-28" in results.sources[0].content
    assert "TEST-NF-24" not in results.sources[0].content


@pytest.mark.parametrize(
    "query",
    [
        "nonstick frying pan warranty",
        "24cm warranty",
        "24cm nonstick wok warranty",
        "TEST-NF-99 warranty",
        "TEST-NF-24-FAKE warranty",
        "TEST-NF-24 ceramic frying pan warranty",
        "TEST-NF-24 TEST-CF-26 warranty",
    ],
)
def test_ambiguity_fails_before_embedding(catalogue, query):
    result = retriever(catalogue, []).search(query)
    assert not result.sources and result.outcome == "clarification_required"


def test_wrong_market_and_stock(catalogue):
    publish_warranty(catalogue, "TEST-NF-24")
    assert (
        retriever(catalogue, [], market="OTHER").search("TEST-NF-24 warranty").outcome
        == "clarification_required"
    )
    result = retriever(catalogue, []).search("TEST-NF-24 in stock today?")
    assert result.outcome == "human_handoff" and not result.sources


def test_withdrawal_and_conflict(catalogue):
    revision = publish_warranty(catalogue, "TEST-NF-24")
    query = "TEST-NF-24 warranty"
    with Session(catalogue[1]) as session, session.begin():
        transition_revision(
            session, revision, catalogue[3], "retired", "FICTIONAL withdrawal"
        )
    assert not retriever(catalogue, [query]).search(query).sources
    with Session(catalogue[1]) as session, session.begin():
        session.get(ProductVariant, identifier("TEST-NF-24")).conflicted = True
    assert retriever(catalogue, []).search(query).outcome == "clarification_required"


def test_expired_and_unapproved_variant_knowledge(catalogue):
    query = "TEST-NF-24 warranty"
    assert not retriever(catalogue, [query]).search(query).sources
    with Session(catalogue[1]) as session, session.begin():
        revision = create_revision(
            session,
            identifier("document:TEST-NF-24:warranty"),
            catalogue[3],
            contents=["FICTIONAL expired warranty"],
            kind="warranty",
            market="LK",
            language="en",
            valid_from=datetime.now(UTC) - timedelta(days=2),
            valid_until=datetime.now(UTC) - timedelta(days=1),
            provenance="fictional expiry",
            reason="fictional",
            variant_id=identifier("TEST-NF-24"),
        )
        transition_revision(
            session, revision.id, catalogue[3], "in_review", "fictional"
        )
        transition_revision(session, revision.id, catalogue[3], "approved", "fictional")
    assert not retriever(catalogue, [query]).search(query).sources


def catalogue_commands(catalogue):
    # All INSERT values are valid against an operator-created draft variant;
    # permission denial cannot be confused with NOT NULL or immutability errors.
    with Session(catalogue[1]) as session, session.begin():
        parent = session.get(ProductVariant, identifier("TEST-NF-24")).product_id
        draft = ProductVariant(
            product_id=parent,
            sku="TEST-PERM-" + uuid4().hex,
            market="LK",
            size_cm=24,
            coating="Nonstick",
            attributes={},
            is_test_data=True,
        )
        session.add(draft)
        session.flush()
        draft_id = draft.id
    return [
        (
            "INSERT INTO product_variants (id,product_id,sku,market,size_cm,coating,attributes,status,is_test_data) VALUES (:id,:parent,:sku,'LK',24,'Nonstick','{}','draft',true)",
            {"id": uuid4(), "parent": parent, "sku": "TEST-PERM-" + uuid4().hex},
        ),
        (
            "INSERT INTO product_aliases (id,variant_id,normalized,is_test_data) VALUES (:id,:variant,'fictional permission alias',true)",
            {"id": uuid4(), "variant": draft_id},
        ),
        ("UPDATE product_variants SET coating='forged'", {}),
        ("UPDATE product_aliases SET normalized='forged'", {}),
        ("DELETE FROM product_variants WHERE id=:id", {"id": draft_id}),
        ("DELETE FROM product_aliases", {}),
        ("TRUNCATE product_aliases", {}),
        ("TRUNCATE product_variants CASCADE", {}),
    ]


def assert_catalogue_denied(catalogue, commands):
    with catalogue[0].connect() as connection:
        assert connection.scalar(text("SELECT current_user")) == "bristo_runtime"
    for command, parameters in commands:
        with pytest.raises(DBAPIError) as error, catalogue[0].begin() as connection:
            connection.execute(text(command), parameters)
        assert error.value.orig.sqlstate == "42501", command


def test_catalog_permissions_and_immutability(catalogue):
    assert_catalogue_denied(catalogue, catalogue_commands(catalogue))
    for command in (
        "UPDATE product_variants SET coating='forged'",
        "UPDATE product_aliases SET normalized='forged'",
    ):
        with pytest.raises(DBAPIError), catalogue[1].begin() as connection:
            connection.execute(text(command))


def variant_migration():
    spec = importlib.util.spec_from_file_location(
        "variant_migration",
        Path("migrations/versions/a643ff02b17d_product_retrieval.py"),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("path", ["migration", "provisioning"])
def test_catalogue_leftover_grants_are_removed(catalogue, path):
    from app.services.provision_runtime import grant_runtime

    commands = catalogue_commands(catalogue)
    with catalogue[1].begin() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
        for table in ("product_variants", "product_aliases"):
            connection.exec_driver_sql(
                f"GRANT ALL ON {table} TO PUBLIC, bristo_runtime"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT (id), UPDATE (id), REFERENCES (id) ON {table} TO PUBLIC, bristo_runtime"
            )
        raw = connection.connection.driver_connection
        if path == "migration":
            variant_migration().secure_catalogue(raw, schema)
        else:
            grant_runtime(raw, schema)
    assert_catalogue_denied(catalogue, commands)


def test_orchestration_requests_clarification(catalogue):
    message = inbound(catalogue[0], "nonstick frying pan warranty")
    result = process_message(
        catalogue[0], message, provider(), retriever(catalogue, [])
    )
    assert result["result"]["outcome"] == "clarification_required"
    assert result["result"]["requires_review"] and result["eligible_for_review"]


def test_variant_migration_roundtrip(catalogue):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location(
        "variants", Path("migrations/versions/a643ff02b17d_product_retrieval.py")
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with catalogue[1].connect() as connection:
        before = connection.scalar(text("SELECT count(*) FROM products"))
        chunks = connection.scalar(text("SELECT count(*) FROM knowledge_chunks"))
    for action in ("downgrade", "upgrade", "downgrade", "upgrade"):
        with (
            catalogue[1].begin() as connection,
            Operations.context(MigrationContext.configure(connection)),
        ):
            getattr(migration, action)()
            assert connection.scalar(text("SELECT count(*) FROM products")) == before
            assert (
                connection.scalar(text("SELECT count(*) FROM knowledge_chunks"))
                == chunks
            )


def test_lexical_ranking_with_equal_vectors(catalogue):
    for body in (
        "FICTIONAL TEST-NF-24 warranty terms",
        "FICTIONAL TEST-NF-24 unrelated terms",
    ):
        with Session(catalogue[1]) as session, session.begin():
            doc = KnowledgeDocument(title="FICTIONAL ranking", is_test_data=True)
            session.add(doc)
            session.flush()
            revision = create_revision(
                session,
                doc.id,
                catalogue[3],
                contents=[body],
                kind="warranty",
                market="LK",
                language="en",
                variant_id=identifier("TEST-NF-24"),
                valid_from=datetime.now(UTC) - timedelta(days=1),
                provenance="fictional ranking",
                reason="fictional",
            )
            transition_revision(
                session, revision.id, catalogue[3], "in_review", "fictional"
            )
            transition_revision(
                session, revision.id, catalogue[3], "approved", "fictional"
            )
            revision_id, doc_id = revision.id, doc.id
        index_document(
            catalogue[1], doc_id, MockEmbeddingProvider({body: unit_vector()})
        )
        with Session(catalogue[1]) as session, session.begin():
            transition_revision(
                session, revision_id, catalogue[3], "published", "fictional"
            )
    results = retriever(catalogue, ["TEST-NF-24 warranty"]).search(
        "TEST-NF-24 warranty"
    )
    assert len(results.sources) == 2 and "warranty" in results.sources[0].content


def test_catalogue_conflict_invalidates_existing_result(catalogue):
    from test_ai_postgres import grounded_provider

    from app.models.domain import AIProcessing
    from app.services.ai_orchestration import eligible_for_review

    publish_warranty(catalogue, "TEST-NF-24")
    query = "TEST-NF-24 warranty"
    source = retriever(catalogue, [query]).search(query).sources[0]
    message = inbound(catalogue[0], query)
    result = process_message(
        catalogue[0], message, grounded_provider(source), retriever(catalogue, [query])
    )
    assert result["eligible_for_review"]
    with Session(catalogue[1]) as session, session.begin():
        session.get(ProductVariant, identifier("TEST-NF-24")).conflicted = True
    with Session(catalogue[0]) as session, session.begin():
        assert not eligible_for_review(session, session.scalar(select(AIProcessing)))


def test_import_refuses_production_flag(catalogue):
    data = dict(catalogue[2], production_allowed=True)
    with pytest.raises(ValueError), Session(catalogue[1]) as session, session.begin():
        import_demo(session, data, catalogue[3])


@pytest.mark.parametrize(
    "history,query,sku",
    [
        (["nonstick frying pan warranty"], "28cm", "TEST-NF-28"),
        (["nonstick frying pan warranty", "28cm"], "Actually 24cm", "TEST-NF-24"),
        (["TEST-NF-24"], "Warranty?", "TEST-NF-24"),
        (["TEST-NF-24"], "TEST-CF-26 warranty", "TEST-CF-26"),
    ],
)
def test_clarification_candidates_and_corrections(catalogue, history, query, sku):
    for candidate in ("TEST-NF-24", "TEST-NF-28", "TEST-CF-26"):
        publish_warranty(catalogue, candidate)
    result = retriever(catalogue, [query]).search_context([*history, query])
    assert result.sources and all(sku in s.content for s in result.sources)


@pytest.mark.parametrize(
    "query", ["24cm nonstick wok warranty", "TEST-NF-99", "ceramic saucepan warranty"]
)
def test_unsupported_switch_breaks_inheritance(catalogue, query):
    publish_warranty(catalogue, "TEST-NF-24")
    result = retriever(catalogue, []).search_context(["TEST-NF-24", query])
    assert result.outcome == "clarification_required" and not result.sources
    result = retriever(catalogue, []).search_context(["TEST-NF-24", query, "Warranty?"])
    assert result.outcome == "clarification_required" and not result.sources


@pytest.mark.parametrize("role_present", [False, True])
def test_catalogue_migration_without_role_and_public_defaults(catalogue, role_present):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = variant_migration()
    role, consumer = "catalogue_role_" + uuid4().hex, "catalogue_reader_" + uuid4().hex
    migration.RUNTIME_ROLE = role
    with catalogue[1].begin() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
        connection.exec_driver_sql(f'CREATE ROLE "{consumer}" NOLOGIN')
        if role_present:
            connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        for name in [role, consumer] if role_present else [consumer]:
            connection.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{schema}" TO "{name}"')
        connection.exec_driver_sql(
            f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT ALL ON TABLES TO PUBLIC'
        )
        products = connection.scalar(text("SELECT count(*) FROM products"))
        chunks = connection.scalar(text("SELECT count(*) FROM knowledge_chunks"))
    try:
        for action in ("downgrade", "upgrade", "downgrade", "upgrade"):
            with (
                catalogue[1].begin() as connection,
                Operations.context(MigrationContext.configure(connection)),
            ):
                getattr(migration, action)()
                assert (
                    connection.scalar(text("SELECT count(*) FROM products")) == products
                )
                assert (
                    connection.scalar(text("SELECT count(*) FROM knowledge_chunks"))
                    == chunks
                )
            if action == "upgrade":
                with catalogue[1].connect() as connection:
                    for table in ("product_variants", "product_aliases"):
                        for privilege in (
                            "SELECT",
                            "INSERT",
                            "UPDATE",
                            "DELETE",
                            "TRUNCATE",
                        ):
                            assert not connection.scalar(
                                text("SELECT has_table_privilege(:role,:table,:priv)"),
                                {
                                    "role": consumer,
                                    "table": f'"{schema}".{table}',
                                    "priv": privilege,
                                },
                            )
                            if role_present:
                                assert connection.scalar(
                                    text(
                                        "SELECT has_table_privilege(:role,:table,:priv)"
                                    ),
                                    {
                                        "role": role,
                                        "table": f'"{schema}".{table}',
                                        "priv": privilege,
                                    },
                                ) == (privilege == "SELECT")
    finally:
        with catalogue[1].begin() as connection:
            for name in [role, consumer] if role_present else [consumer]:
                for table in ("product_variants", "product_aliases"):
                    connection.exec_driver_sql(f'REVOKE ALL ON {table} FROM "{name}"')
                connection.exec_driver_sql(
                    f'REVOKE ALL ON SCHEMA "{schema}" FROM "{name}"'
                )
                connection.exec_driver_sql(f'DROP ROLE "{name}"')


def prepared_expiring_revision(catalogue):
    _runtime, admin, _, actor = catalogue
    body = "FICTIONAL expiring variant warranty"
    with Session(admin) as session, session.begin():
        doc = KnowledgeDocument(title="FICTIONAL expiry regression", is_test_data=True)
        session.add(doc)
        session.flush()
        now = session.scalar(text("SELECT clock_timestamp()"))
        deadline = now + timedelta(seconds=20)
        revision = create_revision(
            session,
            doc.id,
            actor,
            contents=[body],
            kind="warranty",
            market="LK",
            language="en",
            variant_id=identifier("TEST-NF-24"),
            valid_from=now - timedelta(days=1),
            valid_until=deadline,
            provenance="FICTIONAL expiry regression",
            reason="FICTIONAL",
        )
        transition_revision(session, revision.id, actor, "in_review", "FICTIONAL")
        transition_revision(session, revision.id, actor, "approved", "FICTIONAL")
        doc_id, revision_id = doc.id, revision.id
    index_document(admin, doc_id, MockEmbeddingProvider({body: unit_vector()}))
    return revision_id, deadline


def variant_wait_listener(database_engine, reached):
    def detect(conn, cursor, statement, parameters, context, executemany):
        if (
            "pg_advisory_xact_lock_shared" in statement
            and "bristo:variant:" in statement
        ):
            reached.set()

    event.listen(database_engine, "before_cursor_execute", detect)
    return detect


def lock_variant(connection):
    connection.execute(
        text(
            "SELECT pg_advisory_xact_lock(hashtextextended('bristo:variant:' || :id,0))"
        ),
        {"id": str(identifier("TEST-NF-24"))},
    )


@pytest.mark.parametrize("path", ["publication", "retrieval", "review"])
def test_expiry_during_catalogue_lock_wait(catalogue, path):
    from test_ai_postgres import grounded_provider
    from test_knowledge_security import wait_past

    from app.models.domain import AIProcessing
    from app.services.ai_orchestration import eligible_for_review

    runtime, admin, _, actor = catalogue
    revision, deadline = prepared_expiring_revision(catalogue)
    query = "TEST-NF-24 warranty"
    if path != "publication":
        with Session(admin) as session, session.begin():
            transition_revision(session, revision, actor, "published", "FICTIONAL")
    if path == "review":
        source = retriever(catalogue, [query]).search(query).sources[0]
        message = inbound(runtime, query)
        result = process_message(
            runtime, message, grounded_provider(source), retriever(catalogue, [query])
        )
        assert result["eligible_for_review"]
    reached = threading.Event()
    target = admin if path == "publication" else runtime
    listener = variant_wait_listener(target, reached)

    def decision():
        if path == "retrieval":
            return bool(retriever(catalogue, [query]).search(query).sources)
        with Session(target) as session, session.begin():
            if path == "publication":
                try:
                    transition_revision(
                        session, revision, actor, "published", "FICTIONAL"
                    )
                except ValueError:
                    return False
                return True
            return eligible_for_review(session, session.scalar(select(AIProcessing)))

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with admin.begin() as blocker:
                lock_variant(blocker)
                assert blocker.scalar(text("SELECT clock_timestamp()")) < deadline
                future = pool.submit(decision)
                assert reached.wait(10), "Expected catalogue lock was not reached"
                wait_past(blocker, deadline)
            assert future.result(timeout=15) is False
    finally:
        event.remove(target, "before_cursor_execute", listener)


def test_catalogue_invalidation_during_retrieval(catalogue):
    publish_warranty(catalogue, "TEST-NF-24")
    reached = threading.Event()
    listener = variant_wait_listener(catalogue[0], reached)
    query = "TEST-NF-24 warranty"
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with catalogue[1].begin() as blocker:
                lock_variant(blocker)
                future = pool.submit(retriever(catalogue, [query]).search, query)
                assert reached.wait(10)
                blocker.execute(
                    text("UPDATE product_variants SET conflicted=true WHERE id=:id"),
                    {"id": identifier("TEST-NF-24")},
                )
            assert not future.result(timeout=15).sources
    finally:
        event.remove(catalogue[0], "before_cursor_execute", listener)


def test_catalogue_invalidation_during_finalization(catalogue):
    from test_ai_postgres import grounded_provider

    publish_warranty(catalogue, "TEST-NF-24")
    query = "TEST-NF-24 warranty"
    source = retriever(catalogue, [query]).search(query).sources[0]
    message = inbound(catalogue[0], query)
    ai = grounded_provider(source)
    original = ai.compose
    entered, released = threading.Event(), threading.Event()

    def compose(*args):
        entered.set()
        assert released.wait(15)
        return original(*args)

    ai.compose = compose
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            process_message, catalogue[0], message, ai, retriever(catalogue, [query])
        )
        try:
            assert entered.wait(10)
            with catalogue[1].begin() as connection:
                connection.execute(
                    text("UPDATE product_variants SET conflicted=true WHERE id=:id"),
                    {"id": identifier("TEST-NF-24")},
                )
        finally:
            released.set()
        result = future.result(timeout=15)
    assert result["result"]["outcome"] == "insufficient_knowledge"
    assert result["result"]["requires_review"] and not result["result"]["citations"]


def test_active_variant_downgrade_fails_closed_and_legacy_compatibility(catalogue):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from test_ai_postgres import grounded_provider

    keys = [publish_warranty(catalogue, sku) for sku in ("TEST-NF-24", "TEST-NF-28")]
    source = (
        retriever(catalogue, ["TEST-NF-24 warranty"])
        .search("TEST-NF-24 warranty")
        .sources[0]
    )
    message = inbound(catalogue[0], "TEST-NF-24 warranty")
    process_message(
        catalogue[0],
        message,
        grounded_provider(source),
        retriever(catalogue, ["TEST-NF-24 warranty"]),
    )
    spec = importlib.util.spec_from_file_location(
        "legacy_m42", Path("tests/fixtures/milestone42_knowledge.py")
    )
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    with Session(catalogue[1]) as session:
        snapshots = [session.get(KnowledgeRevision, key) for key in keys]
        assert all(
            legacy.publication_ready(
                session, rev, session.scalar(text("SELECT clock_timestamp()"))
            )
            for rev in snapshots
        )
        for rev in snapshots:
            session.expunge(rev)
    migration = variant_migration()
    with (
        pytest.raises(RuntimeError, match="Withdraw active variant"),
        catalogue[1].begin() as connection,
        Operations.context(MigrationContext.configure(connection)),
    ):
        migration.downgrade()
    with catalogue[1].connect() as connection:
        assert (
            connection.scalar(text("SELECT count(*) FROM knowledge_publications")) == 2
        )
        assert connection.scalar(text("SELECT count(*) FROM product_variants")) == 15
    with Session(catalogue[1]) as session, session.begin():
        for key in keys:
            transition_revision(
                session,
                key,
                catalogue[3],
                "retired",
                "FICTIONAL audited downgrade withdrawal",
            )
    tables = (
        "products",
        "knowledge_documents",
        "knowledge_chunks",
        "knowledge_revisions",
        "knowledge_review_events",
        "messages",
        "conversations",
        "ai_processing",
    )
    with catalogue[1].connect() as connection:
        counts = {
            table: connection.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in tables
        }
    for action in ("downgrade", "upgrade"):
        with (
            catalogue[1].begin() as connection,
            Operations.context(MigrationContext.configure(connection)),
        ):
            getattr(migration, action)()
            assert {
                table: connection.scalar(text(f"SELECT count(*) FROM {table}"))
                for table in tables
            } == counts
        with Session(catalogue[1]) as session:
            # Historical contents and manifests survive; old code cannot retrieve
            # the withdrawn 24cm or 28cm evidence as family-wide publications.
            assert all(legacy.intact(session, rev) for rev in snapshots)
            assert not session.execute(legacy.approved_query()).all()


def test_coating_answer_refines_ambiguous_alias_candidates(catalogue):
    from app.models.domain import ProductAlias
    from app.services.product_catalog import resolve_product

    with Session(catalogue[1]) as session, session.begin():
        ids = []
        for base in ("TEST-NF-24", "TEST-CF-26"):
            original = session.get(ProductVariant, identifier(base))
            variant = ProductVariant(
                product_id=original.product_id,
                sku="TEST-CLARIFY-" + uuid4().hex,
                market="LK",
                size_cm=24,
                coating=original.coating,
                attributes={},
                is_test_data=True,
            )
            session.add(variant)
            session.flush()
            session.add(
                ProductAlias(
                    variant_id=variant.id,
                    normalized="fictional skillet",
                    is_test_data=True,
                )
            )
            session.flush()
            approve_variant(session, variant.id, catalogue[3])
            ids.append(variant.id)
    with Session(catalogue[0]) as session:
        first = resolve_product(session, "fictional skillet", "LK")
        assert first.outcome == "clarification_required" and first.variant_id is None
        answer = resolve_product(session, "ceramic", "LK", ["fictional skillet"])
        assert answer.outcome == "resolved" and answer.variant_id == ids[1]


@pytest.mark.parametrize("path", ["migration", "provisioning"])
@pytest.mark.parametrize(
    "unsafe", ["product_variants", "product_aliases", "membership", "createrole"]
)
def test_catalogue_unsafe_role_is_rejected(catalogue, monkeypatch, path, unsafe):
    from app.services import knowledge_security
    from app.services.knowledge_security import validate_runtime
    from app.services.provision_runtime import grant_runtime

    role, parent = "catalogue_unsafe_" + uuid4().hex, "catalogue_parent_" + uuid4().hex
    with catalogue[1].begin() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
        connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        connection.exec_driver_sql(f'CREATE ROLE "{parent}" NOLOGIN')
    try:
        with (
            pytest.raises(RuntimeError, match="Unsafe runtime"),
            catalogue[1].begin() as connection,
        ):
            if unsafe in {"product_variants", "product_aliases"}:
                connection.exec_driver_sql(f'ALTER TABLE {unsafe} OWNER TO "{role}"')
            elif unsafe == "membership":
                connection.exec_driver_sql(f'GRANT "{parent}" TO "{role}"')
            else:
                connection.exec_driver_sql(f'ALTER ROLE "{role}" CREATEROLE')
            if path == "migration":
                migration = variant_migration()
                migration.RUNTIME_ROLE = role
                migration.install_guards(
                    connection.connection.driver_connection, schema
                )
            else:
                monkeypatch.setattr(
                    knowledge_security,
                    "validate_runtime",
                    lambda conn, namespace: validate_runtime(conn, namespace, role),
                )
                grant_runtime(connection.connection.driver_connection, schema)
    finally:
        with catalogue[1].begin() as connection:
            connection.exec_driver_sql(f'DROP ROLE "{role}"')
            connection.exec_driver_sql(f'DROP ROLE "{parent}"')
