# ruff: noqa: F811
"""Permanent acceptance regressions; fictional isolated PostgreSQL only."""

import copy
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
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

from app.integrations.ai import MockAIProvider
from app.models.domain import AIProcessing, Message
from app.services.ai_orchestration import eligible_for_review, process_message
from app.services.demo_catalogue import identifier
from app.services.knowledge_retrieval import EmptyRetriever


def test_exact_sku_correction_discards_old_size(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL TEST-NF-24 size 24 Nonstick")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24", size=24, coating="Nonstick")),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "Sorry, TEST-NF-28 instead")
    result = process_message(
        runtime,
        second,
        MockAIProvider(understanding(action="refine", sku="TEST-NF-28")),
        EmptyRetriever(),
    )
    state, _version = state_for(runtime, second)
    assert state["selected_variant_id"] == str(identifier("TEST-NF-28")), (
        result,
        state,
    )


def test_product_switch_keeps_unrevoked_customer_constraint(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    publish_fact(catalogue, "TEST-CF-26")
    first = inbound(runtime, "FICTIONAL TEST-NF-24. Induction required")
    process_message(
        runtime,
        first,
        MockAIProvider(
            understanding(sku="TEST-NF-24", constraints=["induction_required"])
        ),
        EmptyRetriever(),
    )
    query = "Switch to TEST-CF-26. Warranty?"
    second = next_message(runtime, first, query)
    result = process_message(
        runtime,
        second,
        FactProvider(understanding(action="switch", sku="TEST-CF-26")),
        retrieve(catalogue, [query]),
    )
    state, _ = state_for(runtime, second)
    assert state["preferences"].get("constraints", {}).get("value") == [
        "induction_required"
    ], (result, state)


@pytest.mark.parametrize(
    "bad", ["foreign_provenance", "malformed_candidates", "missing_required_state"]
)
def test_runtime_rejects_invalid_discovery_json(catalogue, conversation_mode, bad):
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL TEST-NF-24")
    foreign = inbound(runtime, "FICTIONAL unrelated conversation")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24")),
        EmptyRetriever(),
    )
    state, version = state_for(runtime, first)
    state["state_version"] = version + 1
    if bad == "foreign_provenance":
        state["preferences"]["product"]["source_message_id"] = str(foreign)
    elif bad == "malformed_candidates":
        state["candidate_variants"] = ["not-a-uuid"]
    else:
        state = {
            key: state[key]
            for key in (
                "schema_version",
                "state_version",
                "ownership_generation",
                "source_message_id",
                "source_hash",
            )
        }
    with Session(runtime) as session:
        conversation = session.get(Message, first).conversation_id
        assert session.scalar(text("SELECT current_user")) == "bristo_runtime"
        assert session.get(Message, foreign).conversation_id != conversation
    with pytest.raises(DBAPIError), runtime.begin() as connection:
        connection.execute(
            text(
                "UPDATE conversations SET discovery_state=CAST(:state AS json),discovery_version=:version WHERE id=:id"
            ),
            {"state": json.dumps(state), "version": version + 1, "id": conversation},
        )


def test_current_mode_requires_fact_validation_on_fresh_review(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    publish_fact(catalogue)
    query = "FICTIONAL TEST-NF-24 warranty"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(understanding(sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    assert result["eligible_for_review"]
    with Session(runtime) as session, session.begin():
        job = session.get(AIProcessing, UUID(result["id"]))
        changed = copy.deepcopy(job.result)
        changed.pop("claims_validated")
        changed["response"] = "FICTIONAL unsupported warranty 999 months and free stock"
        changed["requires_review"] = False
        job.result = changed
    with Session(runtime) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(result["id"]))
        )


def test_provider_extra_prose_is_discarded_in_persisted_result(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    publish_fact(catalogue)
    query = "FICTIONAL TEST-NF-24 warranty"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(understanding(sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    assert result["eligible_for_review"]
    with Session(runtime) as session:
        job = session.get(AIProcessing, UUID(result["id"]))
        assert "UNTRUSTED" not in job.result["response"]
        assert "discounts" not in job.result["response"]
        assert job.result["requires_review"] is True


def test_independent_source_edit_waits_for_decision_transaction(
    catalogue, conversation_mode
):
    runtime, admin, _, _ = catalogue
    publish_fact(catalogue)
    query = "FICTIONAL TEST-NF-24 warranty"
    message = inbound(runtime, query)
    result = process_message(
        runtime,
        message,
        FactProvider(understanding(sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    ready = threading.Event()
    writer_pid = []

    def edit():
        with Session(runtime) as session, session.begin():
            writer_pid.append(session.scalar(text("SELECT pg_backend_pid()")))
            ready.set()
            session.execute(
                text(
                    "UPDATE messages SET body='FICTIONAL edited after review' WHERE id=:id"
                ),
                {"id": message},
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(runtime) as decision, decision.begin():
            decision_pid = decision.scalar(text("SELECT pg_backend_pid()"))
            assert eligible_for_review(
                decision, decision.get(AIProcessing, UUID(result["id"]))
            )
            future = pool.submit(edit)
            assert ready.wait(10)
            blockers = []
            deadline = time.monotonic() + 10
            with admin.connect() as inspector:
                while time.monotonic() < deadline:
                    blockers = inspector.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": writer_pid[0]}
                    )
                    if decision_pid in blockers:
                        break
                    time.sleep(0.01)
            assert decision_pid in blockers, (
                "Writer must actually wait on the decision transaction"
            )
        future.result(timeout=10)
    with Session(runtime) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(result["id"]))
        )


@pytest.mark.parametrize("corruption", ["candidate", "schema", "preference"])
def test_malformed_stored_state_does_not_leave_new_running_claim(
    catalogue, conversation_mode, corruption
):
    runtime, admin, _, _ = catalogue
    first = inbound(runtime, "FICTIONAL TEST-NF-24")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24")),
        EmptyRetriever(),
    )
    state, version = state_for(runtime, first)
    state["state_version"] = version + 1
    state["candidate_variants"] = ["not-a-uuid"]
    if corruption != "candidate":
        state["candidate_variants"] = [str(identifier("TEST-NF-24"))]
        if corruption == "schema":
            state["schema_version"] = 2
        else:
            state["preferences"]["product"]["confidence"] = "invalid"
    with Session(runtime) as session:
        conversation_id = session.get(Message, first).conversation_id
    # The runtime must now reject this corruption. Simulate pre-existing legacy
    # corruption as owner, only inside this generated fictional test schema.
    with admin.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE conversations DISABLE TRIGGER guard_discovery"
        )
        connection.execute(
            text(
                "UPDATE conversations SET discovery_state=CAST(:state AS json),discovery_version=:version WHERE id=:id"
            ),
            {"state": json.dumps(state), "version": version + 1, "id": conversation_id},
        )
        connection.exec_driver_sql(
            "ALTER TABLE conversations ENABLE TRIGGER guard_discovery"
        )
    second = next_message(runtime, first, "Warranty?")
    ai = MockAIProvider(understanding(action="follow_up"))
    try:
        result = process_message(runtime, second, ai, EmptyRetriever())
    except Exception as error:  # noqa: BLE001 -- regression records sanitized failure type only
        with Session(runtime) as session:
            status = session.scalar(
                select(AIProcessing.status).where(
                    AIProcessing.source_message_id == second
                )
            )
        pytest.fail(
            f"Uncaught {type(error).__name__}; durable processing status={status}"
        )
    assert result["status"] == "failed"
    assert result["error_code"] == "invalid_discovery_state"
    assert not ai.calls
    assert process_message(runtime, second, ai, EmptyRetriever())["id"] == result["id"]
    assert not ai.calls
    assert state_for(runtime, first)[0] == state


def test_closing_cannot_override_recognized_complaint(catalogue, conversation_mode):
    runtime = catalogue[0]
    message = inbound(
        runtime, "FICTIONAL TEST-NF-24 coating damaged. I want to complain. Goodbye."
    )
    result = process_message(
        runtime,
        message,
        MockAIProvider(
            understanding(
                action="closing",
                sku="TEST-NF-24",
                intent="complaint",
                information="complaint",
                constraints=["damaged_coating"],
            )
        ),
        EmptyRetriever(),
    )
    assert result["result"]["outcome"] == "human_handoff", result


def test_unknown_coating_cannot_reuse_nonstick_evidence(catalogue, conversation_mode):
    runtime = catalogue[0]
    publish_fact(catalogue)
    first = inbound(runtime, "FICTIONAL TEST-NF-24 size 24 Nonstick")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24", size=24, coating="Nonstick")),
        EmptyRetriever(),
    )
    query = "Actually uncoated. Warranty?"
    second = next_message(runtime, first, query)
    result = process_message(
        runtime,
        second,
        FactProvider(understanding(action="refine", coating="Uncoated")),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] != "answer", (result, state_for(runtime, second))


@pytest.mark.parametrize(
    "column,value",
    [("format_version", 1), ("discovery_version", None), ("source_hash", "forged")],
)
def test_processing_binding_cannot_be_downgraded(
    catalogue, conversation_mode, column, value
):
    runtime = catalogue[0]
    message = inbound(runtime, "TEST-NF-24")
    result = process_message(
        runtime,
        message,
        MockAIProvider(understanding(sku="TEST-NF-24")),
        EmptyRetriever(),
    )
    with pytest.raises(DBAPIError), runtime.begin() as connection:
        connection.execute(
            text(f"UPDATE ai_processing SET {column}=:value WHERE id=:id"),
            {"value": value, "id": UUID(result["id"])},
        )


@pytest.mark.parametrize(
    "mutation", ["missing_flag", "false_flag", "review", "text", "metadata", "language"]
)
def test_factual_result_mutations_fail_fresh_review(
    catalogue, conversation_mode, mutation
):
    runtime = catalogue[0]
    publish_fact(catalogue)
    query = "TEST-NF-24 warranty"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(understanding(sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    with Session(runtime) as session, session.begin():
        job = session.get(AIProcessing, UUID(result["id"]))
        data = copy.deepcopy(job.result)
        if mutation == "missing_flag":
            data.pop("claims_validated")
        elif mutation == "false_flag":
            data["claims_validated"] = False
        elif mutation == "review":
            data["requires_review"] = False
        elif mutation == "text":
            data["response"] = "FICTIONAL warranty 999 months"
        elif mutation == "language":
            data["language"] = []
        else:
            job.understanding = {"schema_version": 1}
        job.result = data
    with Session(runtime) as session, session.begin():
        assert not eligible_for_review(
            session, session.get(AIProcessing, UUID(result["id"]))
        )


@pytest.mark.parametrize("action", ["greeting", "closing", "follow_up"])
def test_complaint_precedes_social_actions(catalogue, conversation_mode, action):
    message = inbound(catalogue[0], "FICTIONAL damaged coating, thanks")
    result = process_message(
        catalogue[0],
        message,
        MockAIProvider(
            understanding(
                action=action, intent="complaint", constraints=["damaged_coating"]
            )
        ),
        EmptyRetriever(),
    )
    assert result["result"]["outcome"] == "human_handoff"


@pytest.mark.parametrize("role_present", [True, False])
def test_integrity_migration_roundtrip_preserves_populated_rows(
    catalogue, role_present
):
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    runtime, admin, _, _ = catalogue
    message = inbound(runtime)
    spec = importlib.util.spec_from_file_location(
        "integrity_revision", "migrations/versions/e17c6a42b905_discovery_integrity.py"
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    if not role_present:
        from uuid import uuid4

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
                connection.scalar(text("SELECT count(*) FROM product_variants")) == 15
            )


def test_supported_compatibility_requires_complete_approved_claim():
    from uuid import uuid4

    from app.integrations.ai import AIProviderError, Source
    from app.integrations.conversation import (
        ApprovedFact,
        ConversationDraft,
        FactualClaim,
    )
    from app.services.fact_grounding import grounded_conversation_answer

    fact = ApprovedFact(
        id="compat",
        predicate="induction_compatible",
        subject="TEST-COMP-24",
        value="true",
        unit="boolean",
        conditions=[],
        chunk_position=0,
        quote="FICTIONAL induction compatible",
    )
    source = Source(
        str(uuid4()),
        str(uuid4()),
        "FICTIONAL",
        fact.quote,
        "hash",
        1,
        facts=(fact.model_dump(),),
    )
    draft = ConversationDraft(
        outcome="answer",
        language="en",
        answer_text="unsupported stock",
        citations=[],
        claims=[
            FactualClaim(
                document_id=source.document_id, chunk_id=source.chunk_id, fact=fact
            )
        ],
    )
    answer = grounded_conversation_answer(
        draft, "en", [source], "specifications", requirements={"induction_required"}
    )
    assert "Verified induction compatibility" in answer["response"]
    assert "stock" not in answer["response"]
    with pytest.raises(AIProviderError):
        grounded_conversation_answer(
            draft,
            "en",
            [source],
            "specifications",
            requirements={"dishwasher_required"},
        )


@pytest.mark.parametrize("path", ["migration", "provisioning"])
@pytest.mark.parametrize("unsafe", ["parameter", "function_owner"])
def test_guard_bypass_privileges_rejected(catalogue, path, unsafe):
    import importlib.util
    from uuid import uuid4

    from app.services.knowledge_security import validate_runtime

    admin = catalogue[1]
    role = "trial_integrity_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(
        "integrity_revision", "migrations/versions/e17c6a42b905_discovery_integrity.py"
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    revision.RUNTIME_ROLE = role
    with admin.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
            if unsafe == "parameter":
                connection.exec_driver_sql(
                    f'GRANT SET ON PARAMETER session_replication_role TO "{role}"'
                )
            else:
                connection.exec_driver_sql(
                    f'ALTER FUNCTION discovery_state_valid(jsonb,uuid,text) OWNER TO "{role}"'
                )
            schema = connection.scalar(text("SELECT current_schema()"))
            with pytest.raises(RuntimeError, match="Unsafe runtime"):
                if path == "migration":
                    revision.install_guards(
                        connection.connection.driver_connection, schema
                    )
                else:
                    validate_runtime(
                        connection.connection.driver_connection, schema, role
                    )
        finally:
            transaction.rollback()


def test_explicit_contradictory_sku_and_size_clarifies(catalogue, conversation_mode):
    runtime = catalogue[0]
    message = inbound(runtime, "FICTIONAL TEST-NF-28 but 24cm")
    result = process_message(
        runtime,
        message,
        MockAIProvider(understanding(action="refine", sku="TEST-NF-28", size=24)),
        EmptyRetriever(),
    )
    assert result["result"]["outcome"] == "clarification_required"
    assert state_for(runtime, message)[0]["selected_variant_id"] is None


def test_published_compatibility_through_runtime_retrieval(
    catalogue, conversation_mode
):
    from datetime import UTC, datetime, timedelta

    from test_ai_postgres import unit_vector

    from app.integrations.ai import MockEmbeddingProvider
    from app.integrations.conversation import ApprovedFact
    from app.models.domain import KnowledgeDocument, ProductVariant
    from app.services.knowledge_lifecycle import create_revision, transition_revision
    from app.services.knowledge_retrieval import index_document
    from app.services.product_catalog import approve_variant

    runtime, admin, _, actor = catalogue
    quote = "FICTIONAL verified induction compatibility for TEST-COMP-24"
    with Session(admin) as session, session.begin():
        parent = session.get(ProductVariant, identifier("TEST-NF-24")).product_id
        variant = ProductVariant(
            product_id=parent,
            sku="TEST-COMP-24",
            market="LK",
            size_cm=24,
            coating="Nonstick",
            attributes={"induction_compatible": True},
            is_test_data=True,
        )
        session.add(variant)
        session.flush()
        approve_variant(session, variant.id, actor)
        doc = KnowledgeDocument(title="FICTIONAL compatibility", is_test_data=True)
        session.add(doc)
        session.flush()
        fact = ApprovedFact(
            id="compat",
            predicate="induction_compatible",
            subject=variant.sku,
            value="true",
            unit="boolean",
            conditions=[],
            chunk_position=0,
            quote=quote,
        )
        revision = create_revision(
            session,
            doc.id,
            actor,
            contents=[quote],
            kind="product",
            market="LK",
            language="en",
            variant_id=variant.id,
            valid_from=datetime.now(UTC) - timedelta(days=1),
            provenance="FICTIONAL",
            reason="FICTIONAL",
            facts=[fact],
        )
        transition_revision(session, revision.id, actor, "in_review", "FICTIONAL")
        transition_revision(session, revision.id, actor, "approved", "FICTIONAL")
        document_id, revision_id = doc.id, revision.id
    index_document(admin, document_id, MockEmbeddingProvider({quote: unit_vector()}))
    with Session(admin) as session, session.begin():
        transition_revision(session, revision_id, actor, "published", "FICTIONAL")
    query = "FICTIONAL TEST-COMP-24 induction required"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(
            understanding(
                sku="TEST-COMP-24",
                information="specifications",
                constraints=["induction_required"],
            )
        ),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "answer", result
    assert result["eligible_for_review"]
    assert result["result"]["requirements"] == ["induction_required"]
