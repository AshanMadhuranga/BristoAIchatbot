# ruff: noqa: F811
"""Second acceptance corrections: fictional schemas, actual runtime SQL roles."""

import copy
import importlib.util
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from test_ai_postgres import unit_vector
from test_conversation_intelligence import (  # noqa: F401
    FactProvider,
    catalogue,
    conversation_mode,
    databases,
    engine,
    inbound,
    next_message,
    publish_fact,
    retrieve,
    state_for,
    understanding,
    webhook_database,
)

from app.core.config import get_settings
from app.integrations.ai import AIProviderError, MockAIProvider, MockEmbeddingProvider
from app.integrations.conversation import ApprovedFact
from app.models.domain import (
    AIProcessing,
    KnowledgeDocument,
    Message,
    Product,
    ProductVariant,
)
from app.services.ai_orchestration import (
    content_hash,
    eligible_for_review,
    fallback,
    process_message,
)
from app.services.demo_catalogue import identifier
from app.services.knowledge_lifecycle import create_revision, transition_revision
from app.services.knowledge_retrieval import EmptyRetriever, index_document
from app.services.product_catalog import approve_variant


def answer(catalogue, sku="TEST-NF-24", information="warranty"):
    query = f"FICTIONAL {sku} {information}"
    message = inbound(catalogue[0], query)
    result = process_message(
        catalogue[0],
        message,
        FactProvider(understanding(sku=sku, information=information)),
        retrieve(catalogue, [query]),
    )
    assert result["eligible_for_review"], result
    return message, result


@pytest.mark.parametrize("other", ["TEST-NF-28", "TEST-CF-26"])
def test_complete_variant_and_product_substitution(catalogue, conversation_mode, other):
    publish_fact(catalogue, "TEST-NF-24", value="12")
    publish_fact(catalogue, other, value="24")
    _, first = answer(catalogue)
    _, second = answer(catalogue, other)
    with Session(catalogue[0]) as session, session.begin():
        job = session.get(AIProcessing, UUID(first["id"]))
        job.result = copy.deepcopy(second["result"])
    with Session(catalogue[0]) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(first["id"]))
        )


@pytest.mark.parametrize("field", ["language", "requested_information", "requirements"])
def test_result_context_is_not_authoritative(catalogue, conversation_mode, field):
    publish_fact(catalogue)
    _, result = answer(catalogue)
    with Session(catalogue[0]) as session, session.begin():
        job = session.get(AIProcessing, UUID(result["id"]))
        changed = copy.deepcopy(job.result)
        changed[field] = {
            "language": "ta",
            "requested_information": "price",
            "requirements": ["induction_required"],
        }[field]
        job.result = changed
    with Session(catalogue[0]) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(result["id"]))
        )


def test_same_context_cross_conversation_and_source_binding(
    catalogue, conversation_mode
):
    publish_fact(catalogue)
    first_message, first = answer(catalogue)
    other_message, other = answer(catalogue)
    assert first_message != other_message
    with Session(catalogue[0]) as session, session.begin():
        job = session.get(AIProcessing, UUID(first["id"]))
        job.result = copy.deepcopy(other["result"])
    # Identical applicable public facts are reusable; conversation identity is
    # independently fenced, never encoded into otherwise valid citations.
    with Session(catalogue[0]) as session, session.begin():
        assert eligible_for_review(
            session, session.get(AIProcessing, UUID(first["id"]))
        )
    with pytest.raises(DBAPIError) as caught, catalogue[0].begin() as connection:
        connection.execute(
            text("UPDATE ai_processing SET source_message_id=:source WHERE id=:id"),
            {"source": other_message, "id": UUID(first["id"])},
        )
    assert caught.value.orig.sqlstate == "42501"


def publish_scoped(
    catalogue, *, sku=None, product_id=None, market="LK", subject="general", value="12"
):
    _, admin, _, actor = catalogue
    quote = f"FICTIONAL {subject} warranty {value} months"
    with Session(admin) as session, session.begin():
        document = KnowledgeDocument(
            title="FICTIONAL scoped warranty", is_test_data=True
        )
        session.add(document)
        session.flush()
        fact = ApprovedFact(
            id="scoped",
            predicate="warranty_months",
            subject=subject,
            value=value,
            unit="months",
            conditions=[],
            chunk_position=0,
            quote=quote,
        )
        revision = create_revision(
            session,
            document.id,
            actor,
            contents=[quote],
            kind="warranty",
            market=market,
            language="en",
            product_id=product_id,
            variant_id=identifier(sku) if sku else None,
            valid_from=datetime.now(UTC) - timedelta(days=1),
            provenance="FICTIONAL",
            reason="FICTIONAL",
            facts=[fact],
        )
        transition_revision(session, revision.id, actor, "in_review", "FICTIONAL")
        transition_revision(session, revision.id, actor, "approved", "FICTIONAL")
        doc_id, rev_id = document.id, revision.id
    index_document(admin, doc_id, MockEmbeddingProvider({quote: unit_vector()}))
    with Session(admin) as session, session.begin():
        transition_revision(session, rev_id, actor, "published", "FICTIONAL")
    return rev_id


def test_family_wide_facts_remain_valid(catalogue, conversation_mode):
    with Session(catalogue[1]) as session:
        parent = session.get(
            Product, session.get(ProductVariant, identifier("TEST-NF-24")).product_id
        )
        parent_id, sku = parent.id, parent.sku
    publish_scoped(catalogue, product_id=parent_id, subject=sku)
    answer(catalogue)
    answer(catalogue, "TEST-NF-28")


def test_cross_market_substitution(catalogue, conversation_mode):
    publish_fact(catalogue)
    _, original = answer(catalogue)
    publish_scoped(catalogue, market="FICTIONAL-OTHER", value="99")
    # Generate a valid other-market general policy answer with an actual approved
    # other-market variant, then substitute its complete result.
    runtime, admin, _, actor = catalogue
    with Session(admin) as session, session.begin():
        parent = session.get(ProductVariant, identifier("TEST-NF-24")).product_id
        variant = ProductVariant(
            sku="TEST-OTHER-24",
            product_id=parent,
            market="FICTIONAL-OTHER",
            size_cm=24,
            coating="Nonstick",
            attributes={},
            is_test_data=True,
        )
        session.add(variant)
        session.flush()
        approve_variant(session, variant.id, actor)
    other_query = "FICTIONAL TEST-OTHER-24 warranty"
    other = process_message(
        runtime,
        inbound(runtime, other_query),
        FactProvider(understanding(sku="TEST-OTHER-24", market="FICTIONAL-OTHER")),
        retrieve(catalogue, [other_query]),
    )
    assert other["eligible_for_review"], other
    with Session(runtime) as session, session.begin():
        session.get(AIProcessing, UUID(original["id"])).result = copy.deepcopy(
            other["result"]
        )
    with Session(runtime) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(original["id"]))
        )


@pytest.mark.parametrize(
    "constraints",
    [{"coating": "Nonstick"}, {"size": 24}, {"size": 28, "coating": "Ceramic"}],
)
def test_conflicting_comparisons_clarify(catalogue, conversation_mode, constraints):
    ai = MockAIProvider(
        understanding(
            labels=["TEST-NF-24", "TEST-CF-26"], information="comparison", **constraints
        )
    )
    message = inbound(catalogue[0], "FICTIONAL comparison with conflicting constraints")
    result = process_message(catalogue[0], message, ai, EmptyRetriever())
    assert (
        result["status"] == "completed"
        and result["result"]["outcome"] == "clarification_required"
    )
    state, _ = state_for(catalogue[0], message)
    assert (
        state["selected_variant_id"] is None
        and state["pending_clarification"] == "conflict"
    )
    assert (
        process_message(catalogue[0], message, ai, EmptyRetriever())["id"]
        == result["id"]
    )
    assert len(ai.calls) == 1


def test_comparison_clarification_retains_candidates(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(
        runtime, "FICTIONAL compare nonstick and ceramic; Nonstick required"
    )
    process_message(
        runtime,
        first,
        MockAIProvider(
            understanding(
                labels=["TEST-NF-24", "TEST-CF-26"],
                coating="Nonstick",
                information="comparison",
            )
        ),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "FICTIONAL yes nonstick warranty")
    result = process_message(
        runtime,
        second,
        MockAIProvider(understanding(action="refine", coating="Nonstick")),
        EmptyRetriever(),
    )
    assert result["status"] == "completed"
    assert state_for(runtime, second)[0]["selected_variant_id"] == str(
        identifier("TEST-NF-24")
    )


@pytest.mark.parametrize("head", [False, True])
def test_direct_completed_legacy_insert_denied(catalogue, conversation_mode, head):
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL first")
    if head:
        process_message(
            runtime,
            first,
            MockAIProvider(understanding(sku="TEST-NF-24")),
            EmptyRetriever(),
        )
    message = next_message(runtime, first, "FICTIONAL current")
    with (
        pytest.raises(DBAPIError) as caught,
        Session(runtime) as session,
        session.begin(),
    ):
        assert session.scalar(text("SELECT current_user")) == "bristo_runtime"
        source = session.get(Message, message)
        session.add(
            AIProcessing(
                source_message_id=message,
                source_hash=content_hash(source.body),
                format_version=1,
                status="completed",
                provider="mock",
                model="scripted-v1",
                result=fallback("human_handoff", "en"),
                outcome="human_handoff",
                is_test_data=True,
            )
        )
        session.flush()
    assert caught.value.orig.sqlstate == "42501"


def test_disabled_mode_cannot_downgrade_established_conversation(
    catalogue, conversation_mode, monkeypatch
):
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL TEST-NF-24")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24")),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "FICTIONAL next")
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "false")
    get_settings.cache_clear()
    ai = MockAIProvider()
    with pytest.raises(AIProviderError, match="configuration"):
        process_message(runtime, second, ai, EmptyRetriever())
    assert not ai.calls
    with Session(runtime) as session:
        assert (
            session.scalar(
                select(AIProcessing).where(AIProcessing.source_message_id == second)
            )
            is None
        )
    with (
        pytest.raises(DBAPIError) as caught,
        Session(runtime) as session,
        session.begin(),
    ):
        source = session.get(Message, second)
        session.add(
            AIProcessing(
                source_message_id=second,
                source_hash=content_hash(source.body),
                status="running",
                provider="mock",
                model="scripted-v1",
                is_test_data=True,
            )
        )
        session.flush()
    assert caught.value.orig.sqlstate == "42501"


@pytest.mark.parametrize("mutation", ["retarget", "combined", "restart", "conflict"])
def test_legacy_identity_and_replay_fences(catalogue, monkeypatch, mutation):
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "false")
    get_settings.cache_clear()
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL original legacy")
    ai = MockAIProvider()
    result = process_message(runtime, first, ai, EmptyRetriever())
    assert result["eligible_for_review"]
    other = inbound(runtime, "FICTIONAL other")
    with Session(runtime) as session:
        other_hash = content_hash(session.get(Message, other).body)
    with pytest.raises(DBAPIError) as caught, runtime.begin() as connection:
        if mutation == "conflict":
            connection.execute(
                text(
                    "INSERT INTO ai_processing(id,source_message_id,source_hash,status,provider,model) VALUES(:id,:source,:hash,'running','mock','scripted-v1') ON CONFLICT(id) DO UPDATE SET source_message_id=excluded.source_message_id,source_hash=excluded.source_hash"
                ),
                {"id": UUID(result["id"]), "source": other, "hash": other_hash},
            )
        else:
            changes = {
                "retarget": "source_message_id=:source",
                "combined": "source_message_id=:source,source_hash=:hash,result=CAST(:result AS json)",
                "restart": "status='running'",
            }[mutation]
            connection.execute(
                text(f"UPDATE ai_processing SET {changes} WHERE id=:id"),
                {
                    "id": UUID(result["id"]),
                    "source": other,
                    "hash": other_hash,
                    "result": "{}",
                },
            )
    assert caught.value.orig.sqlstate == "42501"
    assert process_message(runtime, first, ai, EmptyRetriever())["id"] == result["id"]
    assert len(ai.calls) == 1


@pytest.mark.parametrize(
    "failure",
    ["invalid_proposal", "non_json_proposal", "recognized_guard", "unrelated_guard"],
)
def test_finalization_failure_policy(
    catalogue, conversation_mode, monkeypatch, failure
):
    from app.services import conversation_discovery

    runtime, admin, _, _ = catalogue
    if failure in {"invalid_proposal", "non_json_proposal"}:
        original = conversation_discovery.propose_discovery

        def invalid(*args, **kwargs):
            state = original(*args, **kwargs)
            state["candidate_variants"] = (
                {"invalid"} if failure == "non_json_proposal" else ["invalid"]
            )
            return state

        monkeypatch.setattr(conversation_discovery, "propose_discovery", invalid)
    else:
        code = "BD001" if failure == "recognized_guard" else "P0001"
        with admin.begin() as connection:
            connection.exec_driver_sql(
                f"CREATE OR REPLACE FUNCTION guard_discovery() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='UPDATE' THEN RAISE EXCEPTION 'FICTIONAL forced rejection' USING ERRCODE='{code}',CONSTRAINT='discovery_proposal'; END IF; RETURN NEW; END $$"
            )
    message = inbound(runtime, "FICTIONAL TEST-NF-24")
    ai = MockAIProvider(understanding(sku="TEST-NF-24"))
    if failure == "unrelated_guard":
        with pytest.raises(DBAPIError):
            process_message(runtime, message, ai, EmptyRetriever())
        with Session(runtime) as session:
            assert session.scalar(select(AIProcessing.status)) == "running"
    else:
        result = process_message(runtime, message, ai, EmptyRetriever())
        assert (
            result["status"] == "failed"
            and result["error_code"] == "invalid_discovery_proposal"
        )
        assert not result["eligible_for_review"]
        assert (
            process_message(runtime, message, ai, EmptyRetriever())["id"]
            == result["id"]
        )
        assert state_for(runtime, message) == (None, 0)
    assert len(ai.calls) == 1


@pytest.mark.parametrize("role_present", [True, False])
def test_processing_policy_populated_roundtrip(catalogue, monkeypatch, role_present):
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "false")
    get_settings.cache_clear()
    runtime, admin, _, _ = catalogue
    message = inbound(runtime, "FICTIONAL historical legacy")
    result = process_message(runtime, message, MockAIProvider(), EmptyRetriever())
    spec = importlib.util.spec_from_file_location(
        "claim_revision", "migrations/versions/f29b7c103ae6_processing_context.py"
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    if not role_present:
        revision.RUNTIME_ROLE = "trial_absent_" + uuid4().hex
    for direction in ("downgrade", "upgrade", "downgrade", "upgrade"):
        with (
            admin.begin() as connection,
            Operations.context(MigrationContext.configure(connection)),
        ):
            getattr(revision, direction)()
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM messages WHERE id=:id"), {"id": message}
                )
                == 1
            )
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM ai_processing WHERE id=:id"),
                    {"id": UUID(result["id"])},
                )
                == 1
            )
        with Session(runtime) as session, session.begin():
            assert eligible_for_review(
                session, session.get(AIProcessing, UUID(result["id"]))
            )


def test_processing_policy_downgrade_preserves_discovery_audit(
    catalogue, conversation_mode
):
    runtime, admin, _, _ = catalogue
    message = inbound(runtime, "FICTIONAL TEST-NF-24")
    process_message(
        runtime,
        message,
        MockAIProvider(understanding(sku="TEST-NF-24")),
        EmptyRetriever(),
    )
    spec = importlib.util.spec_from_file_location(
        "claim_revision", "migrations/versions/f29b7c103ae6_processing_context.py"
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    with (
        pytest.raises(RuntimeError, match="Export"),
        admin.begin() as connection,
        Operations.context(MigrationContext.configure(connection)),
    ):
        revision.downgrade()
    assert state_for(runtime, message)[1] == 1


def test_comparison_rejects_a_third_approved_subject(catalogue, conversation_mode):
    for sku, size in [("TEST-NF-24", "24"), ("TEST-NF-28", "28"), ("TEST-CF-26", "26")]:
        publish_fact(catalogue, sku, predicate="size_cm", value=size)
    results = []
    for pair in [("TEST-NF-24", "TEST-NF-28"), ("TEST-NF-24", "TEST-CF-26")]:
        query = "FICTIONAL compare " + " and ".join(pair)
        result = process_message(
            catalogue[0],
            inbound(catalogue[0], query),
            FactProvider(understanding(labels=list(pair), information="comparison")),
            retrieve(catalogue, [query]),
        )
        assert result["eligible_for_review"], result
        results.append(result)
    with Session(catalogue[0]) as session, session.begin():
        session.get(AIProcessing, UUID(results[0]["id"])).result = copy.deepcopy(
            results[1]["result"]
        )
    with Session(catalogue[0]) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(results[0]["id"]))
        )


def test_newer_worker_wins_over_invalid_older_proposal(
    catalogue, conversation_mode, monkeypatch
):
    from app.services import conversation_discovery

    runtime = catalogue[0]
    entered, release = threading.Event(), threading.Event()
    original = conversation_discovery.propose_discovery
    first = inbound(runtime, "FICTIONAL TEST-NF-24 older turn")

    def proposal(*args, **kwargs):
        state = original(*args, **kwargs)
        if str(args[3]) == str(first):
            state["candidate_variants"] = ["invalid"]
        return state

    monkeypatch.setattr(conversation_discovery, "propose_discovery", proposal)

    class Older(MockAIProvider):
        def analyze(self, *args, **kwargs):
            entered.set()
            assert release.wait(25)
            return super().analyze(*args, **kwargs)

    older = Older(understanding(sku="TEST-NF-24"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(process_message, runtime, first, older, EmptyRetriever())
        try:
            assert entered.wait(25)
            latest = next_message(runtime, first, "FICTIONAL TEST-NF-28 correction")
            newer = process_message(
                runtime,
                latest,
                MockAIProvider(understanding(sku="TEST-NF-28")),
                EmptyRetriever(),
            )
            head = state_for(runtime, latest)
        finally:
            release.set()
        old = pending.result(timeout=25)
    assert old["error_code"] == "superseded" and not old["eligible_for_review"]
    assert state_for(runtime, latest) == head and newer["eligible_for_review"]
    assert process_message(runtime, first, older, EmptyRetriever())["id"] == old["id"]
    assert len(older.calls) == 1


def test_quarantined_worker_is_not_overwritten(
    catalogue, conversation_mode, monkeypatch
):
    from app.services import conversation_discovery

    runtime = catalogue[0]
    original = conversation_discovery.propose_discovery

    def invalid(*args, **kwargs):
        state = original(*args, **kwargs)
        state["candidate_variants"] = ["invalid"]
        return state

    monkeypatch.setattr(conversation_discovery, "propose_discovery", invalid)

    class Quarantined(MockAIProvider):
        def analyze(self, *args, **kwargs):
            with Session(runtime) as session, session.begin():
                job = session.scalars(select(AIProcessing)).one()
                job.status = "uncertain"
                job.error_code = "interrupted"
                job.outcome = "provider_error"
                job.result = fallback("provider_error", "en")
            return super().analyze(*args, **kwargs)

    ai = Quarantined(understanding(sku="TEST-NF-24"))
    message = inbound(runtime, "FICTIONAL TEST-NF-24")
    result = process_message(runtime, message, ai, EmptyRetriever())
    assert result["status"] == "uncertain" and result["error_code"] == "interrupted"
    assert state_for(runtime, message) == (None, 0)
    assert (
        process_message(runtime, message, ai, EmptyRetriever())["status"] == "uncertain"
    )
    assert len(ai.calls) == 1


def test_lost_queue_owner_cannot_record_invalid_proposal(
    catalogue, conversation_mode, monkeypatch
):
    from app.models.domain import IntegrationJob
    from app.services import ai_worker, conversation_discovery
    from app.services.ai_queue import schedule

    runtime = catalogue[0]
    message = inbound(runtime, "FICTIONAL TEST-NF-24")
    with Session(runtime) as session, session.begin():
        source = session.get(Message, message)
        source.provider_scope = "whatsapp:fictional-queue"
        session.flush()
        schedule(session, source)
    original = conversation_discovery.propose_discovery

    def invalid(*args, **kwargs):
        state = original(*args, **kwargs)
        state["candidate_variants"] = ["invalid"]
        return state

    monkeypatch.setattr(conversation_discovery, "propose_discovery", invalid)

    class LostOwner(MockAIProvider):
        def analyze(self, *args, **kwargs):
            with Session(runtime) as session, session.begin():
                queue = session.scalars(select(IntegrationJob)).one()
                queue.attempts = 2
                queue.updated_at = datetime.now(UTC) - timedelta(minutes=17)
            return super().analyze(*args, **kwargs)

    ai = LostOwner(understanding(sku="TEST-NF-24"))
    assert ai_worker._run_one(runtime, ai)
    with Session(runtime) as session, session.begin():
        processing = session.scalars(select(AIProcessing)).one()
        assert processing.status == "running" and processing.error_code is None
        processing.created_at = datetime.now(UTC) - timedelta(minutes=17)
    # Recovery reads the committed claim; it never executes either provider again.
    assert ai_worker._run_one(
        runtime, MockAIProvider(error=AIProviderError("no_replay"))
    )
    with Session(runtime) as session:
        assert session.scalars(select(AIProcessing)).one().status == "uncertain"
        assert session.scalars(select(IntegrationJob)).one().status == "failed"
    assert state_for(runtime, message) == (None, 0) and len(ai.calls) == 1


def test_conflict_do_nothing_cannot_insert_completed_claim(catalogue, monkeypatch):
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "false")
    get_settings.cache_clear()
    runtime = catalogue[0]
    message = inbound(runtime, "FICTIONAL genuine legacy")
    result = process_message(runtime, message, MockAIProvider(), EmptyRetriever())
    with Session(runtime) as session:
        source = session.get(Message, message)
        source_hash = content_hash(source.body)
    with pytest.raises(DBAPIError) as caught, runtime.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO ai_processing(source_message_id,source_hash,status,provider,model) VALUES(:source,:hash,'completed','mock','scripted-v1') ON CONFLICT(source_message_id) DO NOTHING"
            ),
            {"source": message, "hash": source_hash},
        )
    assert caught.value.orig.sqlstate == "42501"
    with Session(runtime) as session, session.begin():
        assert eligible_for_review(
            session, session.get(AIProcessing, UUID(result["id"]))
        )


@pytest.mark.parametrize(
    "unsafe",
    [
        "createrole",
        "parameter",
        "function_owner",
        "message_owner",
        "source_function_owner",
    ],
)
def test_new_migration_rejects_unsafe_runtime(catalogue, unsafe):
    admin = catalogue[1]
    role = "trial_claim_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(
        "claim_revision", "migrations/versions/f29b7c103ae6_processing_context.py"
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    revision.RUNTIME_ROLE = role
    with admin.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(
                f'CREATE ROLE "{role}" NOLOGIN'
                + (" CREATEROLE" if unsafe == "createrole" else "")
            )
            if unsafe == "parameter":
                connection.exec_driver_sql(
                    f'GRANT SET ON PARAMETER session_replication_role TO "{role}"'
                )
            if unsafe == "function_owner":
                connection.exec_driver_sql(
                    f'ALTER FUNCTION guard_processing_format() OWNER TO "{role}"'
                )
            if unsafe == "message_owner":
                connection.exec_driver_sql(f'ALTER TABLE messages OWNER TO "{role}"')
            if unsafe == "source_function_owner":
                connection.exec_driver_sql(
                    f'ALTER FUNCTION guard_processing_source() OWNER TO "{role}"'
                )
            schema = connection.scalar(text("SELECT current_schema()"))
            with pytest.raises(RuntimeError, match="Unsafe runtime"):
                revision.install_guards(connection.connection.driver_connection, schema)
        finally:
            transaction.rollback()


@pytest.mark.parametrize(
    "table,trigger",
    [
        ("conversations", "guard_discovery"),
        ("ai_processing", "guard_processing_format"),
    ],
)
def test_processing_migration_requires_enabled_guards(catalogue, table, trigger):
    admin = catalogue[1]
    spec = importlib.util.spec_from_file_location(
        "claim_revision", "migrations/versions/f29b7c103ae6_processing_context.py"
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    with admin.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(
                f'ALTER TABLE "{table}" DISABLE TRIGGER "{trigger}"'
            )
            schema = connection.scalar(text("SELECT current_schema()"))
            with pytest.raises(RuntimeError, match="Enabled discovery guards"):
                revision.install_guards(connection.connection.driver_connection, schema)
        finally:
            transaction.rollback()


@pytest.mark.parametrize("change", ["conversation", "direction"])
def test_processed_source_cannot_move_conversations(catalogue, monkeypatch, change):
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "false")
    get_settings.cache_clear()
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL legacy source")
    process_message(runtime, first, MockAIProvider(), EmptyRetriever())
    other = inbound(runtime, "FICTIONAL other customer")
    with Session(runtime) as session:
        target = session.get(Message, other).conversation_id
    with pytest.raises(DBAPIError) as caught, runtime.begin() as connection:
        connection.execute(
            text(
                "UPDATE messages SET "
                + (
                    "conversation_id=:target"
                    if change == "conversation"
                    else "direction='outbound'"
                )
                + " WHERE id=:id"
            ),
            {"target": target, "id": first},
        )
    assert caught.value.orig.sqlstate == "42501"


def test_failed_first_discovery_claim_cannot_downgrade(
    catalogue, conversation_mode, monkeypatch
):
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL first conversation trial")
    process_message(
        runtime,
        first,
        MockAIProvider(error=AIProviderError("timeout")),
        EmptyRetriever(),
    )
    assert state_for(runtime, first) == (None, 0)
    second = next_message(runtime, first, "FICTIONAL another question")
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "false")
    get_settings.cache_clear()
    ai = MockAIProvider()
    with pytest.raises(AIProviderError, match="configuration"):
        process_message(runtime, second, ai, EmptyRetriever())
    assert not ai.calls
    with (
        pytest.raises(DBAPIError) as caught,
        Session(runtime) as session,
        session.begin(),
    ):
        source = session.get(Message, second)
        session.add(
            AIProcessing(
                source_message_id=second,
                source_hash=content_hash(source.body),
                status="running",
                provider="mock",
                model="scripted-v1",
            )
        )
        session.flush()
    assert caught.value.orig.sqlstate == "42501"


def test_source_move_waits_for_concurrent_claim(catalogue):
    runtime, admin, _, _ = catalogue
    first = inbound(runtime, "FICTIONAL source to claim")
    other = inbound(runtime, "FICTIONAL different conversation")
    with Session(runtime) as session:
        target = session.get(Message, other).conversation_id
    ready = threading.Event()
    writer = []

    def move():
        try:
            with runtime.begin() as connection:
                writer.append(connection.scalar(text("SELECT pg_backend_pid()")))
                ready.set()
                connection.execute(
                    text("UPDATE messages SET conversation_id=:target WHERE id=:id"),
                    {"target": target, "id": first},
                )
        except DBAPIError as error:
            return error.orig.sqlstate
        return "moved"

    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(runtime) as session, session.begin():
            pid = session.scalar(text("SELECT pg_backend_pid()"))
            source = session.get(Message, first)
            session.add(
                AIProcessing(
                    source_message_id=first,
                    source_hash=content_hash(source.body),
                    status="running",
                    provider="mock",
                    model="scripted-v1",
                )
            )
            session.flush()
            future = pool.submit(move)
            assert ready.wait(10)
            deadline = time.monotonic() + 10
            blocked = []
            with admin.connect() as inspector:
                while time.monotonic() < deadline:
                    blocked = inspector.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": writer[0]}
                    )
                    if pid in blocked:
                        break
                    time.sleep(0.01)
            assert pid in blocked, (
                "Source edit must actually wait for the claim transaction"
            )
        assert future.result(timeout=10) == "42501"
