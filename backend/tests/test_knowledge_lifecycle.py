"""Fictional lifecycle scenarios using real restricted PostgreSQL connections."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from test_ai_postgres import (  # noqa: F401
    databases,
    engine,
    grounded_provider,
    inbound,
    unit_vector,
    webhook_database,
)

from app.integrations.ai import MockEmbeddingProvider
from app.models.domain import (
    AIProcessing,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeReviewEvent,
    KnowledgeRevision,
    StaffUser,
)
from app.services.ai_orchestration import eligible_for_review, process_message
from app.services.knowledge_lifecycle import create_revision, transition_revision
from app.services.knowledge_retrieval import PgvectorRetriever, index_document


@pytest.fixture
def corpus(databases):  # noqa: F811
    runtime, admin = databases
    with Session(admin) as session, session.begin():
        actor = StaffUser(
            email=f"{uuid4()}@example.invalid",
            display_name="FICTIONAL reviewer",
            is_test_data=True,
        )
        doc = KnowledgeDocument(title="FICTIONAL policies", is_test_data=True)
        session.add_all([actor, doc])
        session.flush()
        return runtime, admin, actor.id, doc.id


def draft(corpus, *, body="FICTIONAL warranty sample.", **kwargs):
    _, admin, actor, doc = corpus
    with Session(admin) as session, session.begin():
        revision = create_revision(
            session,
            doc,
            actor,
            contents=[body],
            kind=kwargs.pop("kind", "warranty"),
            market=kwargs.pop("market", "fictional"),
            language="en",
            valid_from=kwargs.pop("valid_from", datetime.now(UTC) - timedelta(days=1)),
            provenance="fictional test only",
            reason="fictional review",
            **kwargs,
        )
        return revision.id


def action(corpus, revision, target, **kwargs):
    _, admin, actor, _ = corpus
    with Session(admin) as session, session.begin():
        transition_revision(
            session, revision, actor, target, "fictional action", **kwargs
        )


def approve(corpus, revision):
    action(corpus, revision, "in_review")
    action(corpus, revision, "approved")


def embed(corpus):
    _, admin, _, doc = corpus
    with Session(admin) as session:
        bodies = session.scalars(
            select(KnowledgeChunk.content).where(KnowledgeChunk.document_id == doc)
        ).all()
    index_document(
        admin, doc, MockEmbeddingProvider({body: unit_vector() for body in bodies})
    )


def publish(corpus, revision, **kwargs):
    approve(corpus, revision)
    embed(corpus)
    action(corpus, revision, "published", **kwargs)


def retrieve(corpus, **kwargs):
    return (
        PgvectorRetriever(
            corpus[0], MockEmbeddingProvider({"query": unit_vector()}), **kwargs
        )
        .search("query")
        .sources
    )


def test_lifecycle_withdrawal_invalidates_draft(corpus):
    revision = draft(corpus)
    publish(corpus, revision)
    source = retrieve(corpus)[0]
    message = inbound(corpus[0])
    result = process_message(
        corpus[0],
        message,
        grounded_provider(source),
        PgvectorRetriever(
            corpus[0],
            MockEmbeddingProvider({"FICTIONAL customer question": unit_vector()}),
        ),
    )
    assert result["eligible_for_review"]
    action(corpus, revision, "retired")
    assert not retrieve(corpus)
    with Session(corpus[0]) as session, session.begin():
        job = session.scalar(select(AIProcessing))
        assert not eligible_for_review(session, job)
        assert job.result["citations"][0]["chunk_id"] == source.chunk_id
    with Session(corpus[1]) as session:
        assert session.get(KnowledgeChunk, UUID(source.chunk_id)) is not None
        assert len(session.scalars(select(KnowledgeReviewEvent)).all()) == 5


@pytest.mark.parametrize(
    "table",
    [
        "knowledge_revisions",
        "knowledge_publications",
        "knowledge_review_events",
        "knowledge_chunks",
        "knowledge_documents",
    ],
)
def test_runtime_read_only(corpus, table):
    with corpus[0].connect() as connection:
        assert connection.scalar(text("SELECT current_user")) == "bristo_runtime"
        connection.execute(text(f"SELECT * FROM {table}"))
    for command in (
        f"DELETE FROM {table}",
        f"UPDATE {table} SET is_test_data=false",
        f"INSERT INTO {table} (id) VALUES (gen_random_uuid())",
    ):
        with pytest.raises(DBAPIError), corpus[0].begin() as connection:
            connection.execute(text(command))


def test_revision_immutability_and_edit_as_new(corpus):
    old = draft(corpus)
    publish(corpus, old)
    for command in (
        "UPDATE knowledge_revisions SET manifest_hash='forged'",
        "UPDATE knowledge_chunks SET content='forged'",
        "DELETE FROM knowledge_review_events",
    ):
        with pytest.raises(DBAPIError), corpus[1].begin() as connection:
            connection.execute(text(command))
    new = draft(corpus, body="FICTIONAL updated warranty.")
    with Session(corpus[1]) as session:
        assert session.get(KnowledgeRevision, new).status == "draft"
        assert session.get(KnowledgeRevision, old).status == "published"
    assert retrieve(corpus)[0].content == "FICTIONAL warranty sample."


def test_approval_hash_and_invalid_transitions(corpus):
    revision = draft(corpus)
    with pytest.raises(ValueError):
        action(corpus, revision, "published")
    approve(corpus, revision)
    with pytest.raises(DBAPIError), corpus[1].begin() as connection:
        connection.execute(
            text("UPDATE knowledge_revisions SET approved_hash='forged'")
        )
    with pytest.raises(ValueError):
        action(corpus, revision, "published")  # no embeddings
    with pytest.raises(ValueError):
        action(corpus, revision, "draft")


@pytest.mark.parametrize(
    "case", ["expired", "future", "conflict", "wrong_market", "stale"]
)
def test_ineligible_evidence(corpus, case):
    kwargs = {}
    if case == "expired":
        kwargs["valid_until"] = datetime.now(UTC) - timedelta(hours=1)
    if case == "future":
        kwargs["valid_from"] = datetime.now(UTC) + timedelta(days=1)
    if case == "conflict":
        kwargs["conflict"] = True
    revision = draft(corpus, **kwargs)
    if case == "conflict":
        action(corpus, revision, "in_review")
        with pytest.raises(ValueError):
            action(corpus, revision, "approved")
    else:
        approve(corpus, revision)
        embed(corpus)
        if case in {"expired", "future"}:
            with pytest.raises(ValueError):
                action(corpus, revision, "published")
        else:
            action(corpus, revision, "published")
    if case == "stale":
        with corpus[1].begin() as connection:
            connection.execute(
                text("UPDATE knowledge_chunks SET embedding_hash='stale'")
            )
    assert not retrieve(
        corpus, **({"market": "other"} if case == "wrong_market" else {})
    )


def test_atomic_replacement_and_rollback(corpus):
    old = draft(corpus)
    publish(corpus, old)
    new = draft(corpus, body="FICTIONAL replacement.")
    approve(corpus, new)
    embed(corpus)
    with pytest.raises(RuntimeError), Session(corpus[1]) as session, session.begin():
        transition_revision(
            session, new, corpus[2], "published", "fictional", expected_publication=old
        )
        raise RuntimeError("rollback")
    assert retrieve(corpus)[0].content == "FICTIONAL warranty sample."
    action(corpus, new, "published", expected_publication=old)
    assert retrieve(corpus)[0].content == "FICTIONAL replacement."
    with Session(corpus[1]) as session:
        assert session.get(KnowledgeRevision, old).status == "superseded"


def test_concurrent_publish(corpus):
    revisions = [draft(corpus, body=f"FICTIONAL candidate {n}") for n in range(2)]
    # Index each revision before submitting the next: index_document selects approved chunks.
    for revision in revisions:
        approve(corpus, revision)
    embed(corpus)
    barrier = Barrier(2)

    def contender(revision):
        barrier.wait(timeout=10)
        try:
            action(corpus, revision, "published")
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(contender, revisions)) == [False, True]


def test_legacy_excluded(corpus):
    with Session(corpus[1]) as session, session.begin():
        doc = session.get(KnowledgeDocument, corpus[3])
        doc.status, doc.approved_by, doc.approved_at = (
            "approved",
            corpus[2],
            datetime.now(UTC),
        )
        session.add(
            KnowledgeChunk(
                document_id=doc.id,
                position=0,
                content="FICTIONAL legacy",
                embedding=unit_vector(),
                embedding_model="fixture-embedding-v1",
                embedding_hash="irrelevant",
            )
        )
    assert not retrieve(corpus)


def test_fictional_scope_fixtures(corpus):
    for kind, body in (
        ("warranty", "FICTIONAL non-stick frying pan, 24cm. Warranty scenario A."),
        ("delivery", "FICTIONAL delivery scenario A."),
        ("returns", "FICTIONAL returns scenario A."),
        ("cooking", "FICTIONAL general recipe scenario; no product safety claims."),
    ):
        revision = draft(corpus, kind=kind, body=body)
        with Session(corpus[1]) as session:
            assert session.get(KnowledgeRevision, revision).manifest["kind"] == kind


def test_applicability_and_cooking_separation(corpus):
    from app.models.domain import Product

    with Session(corpus[1]) as session, session.begin():
        product = Product(
            sku="FICTIONAL-PAN-24",
            name="FICTIONAL non-stick 24cm frying pan",
            status="approved",
            is_test_data=True,
        )
        session.add(product)
        session.flush()
        product_id = product.id
    revision = draft(
        corpus,
        kind="care",
        product_id=product_id,
        body="FICTIONAL cleaning instructions; development only.",
    )
    publish(corpus, revision)
    assert not retrieve(corpus)
    assert retrieve(corpus, product_id=product_id, kinds={"care"})
    assert not retrieve(corpus, kinds={"cooking"})
    with pytest.raises(ValueError):
        retrieve(corpus, kinds={"care", "cooking"})
    with pytest.raises(ValueError):
        draft(corpus, kind="cooking", product_id=product_id)


def test_manifest_tampering_rejected_before_embedding(corpus):
    revision = draft(corpus)
    approve(corpus, revision)
    with pytest.raises(DBAPIError), Session(corpus[1]) as session, session.begin():
        session.add(
            KnowledgeChunk(
                document_id=corpus[3],
                revision_id=revision,
                position=99,
                content="FICTIONAL injected",
            )
        )
        session.flush()
    embed(corpus)
    action(corpus, revision, "published")


def test_revision_migration_round_trip(corpus):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    _, admin, _actor, doc = corpus
    with Session(admin) as session, session.begin():
        legacy = KnowledgeChunk(
            document_id=doc, position=0, content="FICTIONAL preserved legacy citation"
        )
        session.add(legacy)
        session.flush()
        chunk_id = legacy.id
    spec = importlib.util.spec_from_file_location(
        "knowledge_migration",
        Path("migrations/versions/f420a9b713ce_knowledge_lifecycle.py"),
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    variant_spec = importlib.util.spec_from_file_location(
        "variant_migration",
        Path("migrations/versions/a643ff02b17d_product_retrieval.py"),
    )
    variant_migration = importlib.util.module_from_spec(variant_spec)
    variant_spec.loader.exec_module(variant_migration)
    for step in ("downgrade", "upgrade", "downgrade", "upgrade"):
        with (
            admin.begin() as connection,
            Operations.context(MigrationContext.configure(connection)),
        ):
            if step == "downgrade":
                variant_migration.downgrade()
            getattr(migration, step)()
            if step == "upgrade":
                variant_migration.upgrade()
            assert (
                connection.scalar(
                    text("SELECT content FROM knowledge_chunks WHERE id=:id"),
                    {"id": chunk_id},
                )
                == "FICTIONAL preserved legacy citation"
            )
            assert (
                connection.scalar(text("SELECT count(*) FROM knowledge_documents")) == 1
            )
    revision = draft(corpus)
    publish(corpus, revision)
    assert retrieve(corpus)


def test_invalid_evidence_can_still_be_retired(corpus):
    revision = draft(corpus)
    with Session(corpus[1]) as session, session.begin():
        session.add(
            KnowledgeChunk(
                document_id=corpus[3],
                revision_id=revision,
                position=99,
                content="FICTIONAL extra draft chunk",
            )
        )
    with pytest.raises(ValueError):
        action(corpus, revision, "in_review")
    action(corpus, revision, "retired")
    with Session(corpus[1]) as session:
        assert session.get(KnowledgeRevision, revision).status == "retired"


def test_rejected_review_reason_does_not_mutate_state(corpus):
    revision = draft(corpus)
    action(corpus, revision, "in_review")
    with Session(corpus[1]) as session, session.begin():  # noqa: SIM117 -- commit after the caught rejection
        with pytest.raises(ValueError):
            transition_revision(session, revision, corpus[2], "approved", "")
    with Session(corpus[1]) as session:
        saved = session.get(KnowledgeRevision, revision)
        assert saved.status == "in_review" and saved.approved_hash is None
