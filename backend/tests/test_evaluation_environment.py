"""Offline M4.5A contracts and real isolated PostgreSQL fictional workflows."""

from copy import deepcopy
from datetime import timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.evaluation.benchmarks import fact_references, journeys, understanding
from app.evaluation.config import EvaluationSettings, require_offline
from app.evaluation.dataset import cleanup_dataset, import_dataset, inspect_dataset
from app.evaluation.environment import engines, setup
from app.evaluation.knowledge import (
    VERSION,
    identifier,
    load_bundle,
    mock_embedder,
    records,
)
from app.integrations.ai import MockAIProvider, ProviderResult
from app.integrations.conversation import ConversationDraft, FactualClaim
from app.models.domain import (
    AIProcessing,
    Conversation,
    Customer,
    CustomerChannelIdentity,
    IntegrationJob,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePublication,
    KnowledgeReviewEvent,
    KnowledgeRevision,
    Message,
    Product,
    ProductAlias,
    ProductVariant,
    WhatsAppOutbound,
)
from app.services.ai_orchestration import process_message
from app.services.fact_grounding import render_fact, requested_coverage, validate_fact
from app.services.knowledge_retrieval import PgvectorRetriever, ProductAwareRetriever

ADMIN = "postgresql+psycopg://bristo_eval_owner:fictional-owner@127.0.0.1:5545/bristo_m45_eval"
RUNTIME = "postgresql+psycopg://bristo_runtime:fictional-runtime@127.0.0.1:5545/bristo_m45_eval"


@pytest.mark.parametrize(
    "target", ["bristo_local", "bristo_phase2_test", "production", ""]
)
def test_evaluation_rejects_other_databases(target):
    with pytest.raises(ValidationError):
        EvaluationSettings(
            admin_database_url=ADMIN.replace("bristo_m45_eval", target),
            runtime_database_url=RUNTIME,
        )


@pytest.mark.parametrize(
    "replacement",
    [
        ("127.0.0.1", "example.invalid"),
        (":5545", ":5432"),
        ("bristo_eval_owner", "bristo_runtime"),
        ("postgresql+psycopg", "sqlite"),
    ],
)
def test_evaluation_rejects_wrong_endpoint_or_credentials(replacement):
    with pytest.raises(ValidationError):
        EvaluationSettings(
            admin_database_url=ADMIN.replace(*replacement), runtime_database_url=RUNTIME
        )


def test_evaluation_secrets_are_separate_and_repr_hidden():
    settings = EvaluationSettings(
        admin_database_url=ADMIN, runtime_database_url=RUNTIME
    )
    assert "fictional-owner" not in repr(settings) and "fictional-runtime" not in repr(
        settings
    )
    with pytest.raises(ValidationError):
        EvaluationSettings(
            admin_database_url=ADMIN,
            runtime_database_url=RUNTIME.replace(
                "fictional-runtime", "fictional-owner"
            ),
        )


@pytest.mark.parametrize(
    "flag,value",
    [
        ("ai_openai_enabled", True),
        ("ai_openai_synthetic_trial", True),
        ("ai_scheduling_enabled", True),
        ("whatsapp_outbound_enabled", True),
        ("ai_provider", "openai"),
    ],
)
def test_evaluation_requires_disabled_external_capabilities(monkeypatch, flag, value):
    monkeypatch.setattr(get_settings(), flag, value)
    with pytest.raises(ValueError, match="offline mock-only"):
        require_offline()


def test_versioned_bundle_and_benchmark_consistency():
    import json
    from pathlib import Path

    catalogue, knowledge = load_bundle()
    assert catalogue == json.loads(
        Path("tests/fixtures/bristo_demo_catalogue.json").read_text(encoding="utf-8")
    )
    assert len(catalogue["products"]) == 15
    assert knowledge["native_review"] == "pending"
    refs = fact_references()
    for item in catalogue["products"]:
        assert refs[item["sku"] + ":product:price"]["value"] == str(item["price_lkr"])
        assert refs[item["sku"] + ":warranty:warranty_months"]["value"] == str(
            item["warranty_months"]
        )
    for faq in knowledge["faq"]:
        if "fact" in faq:
            assert faq["fact"] in refs
    assert refs["TEST-NF-24:product:price"]["value"] == "3850"
    assert refs["general:delivery:delivery_available"]["value"] == "false"
    assert (
        refs["general:returns:returns_days"]["conditions"]
        == knowledge["returns_conditions"]
    )
    assert {r["scenario"] for r in records()} == {
        "published",
        "missing",
        "conflicting",
        "withdrawn",
        "expired",
    }
    assert {j["language"] for j in journeys()} == {
        "en",
        "si",
        "ta",
        "si-Latn",
        "si-en",
        "ta-en",
    }
    assert all(j["native_review"] == "pending" for j in journeys())


@pytest.fixture(scope="module")
def evaluation_database():
    import os

    if not os.environ.get("BRISTO_EVAL_ADMIN_DATABASE_URL"):
        pytest.skip(
            "Use tests/run_m45a.py for isolated evaluation integration coverage"
        )
    settings = EvaluationSettings()
    setup(settings)
    setup(settings)  # Same credentials, migrations and grants; never rotate a secret.
    draft = import_dataset(settings)
    assert draft["variants"] == 15 and draft["indexed_chunks"] == 0
    from app.evaluation import dataset

    install = dataset.install_record
    installed = []

    def interrupted(owner, record):
        if len(installed) == 2:
            raise RuntimeError("FICTIONAL interrupted import")
        install(owner, record)
        installed.append(record["key"])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dataset, "install_record", interrupted)
        with pytest.raises(RuntimeError, match="FICTIONAL interrupted import"):
            import_dataset(settings, approve=True)
    ready = import_dataset(settings, approve=True)
    assert ready["dataset_status"] == "approved"
    assert ready["revisions"] == {"published": 60, "in_review": 1, "retired": 1}
    assert ready["indexed_chunks"] == 61
    assert ready == import_dataset(settings, approve=True)
    owner, runtime = engines(settings)
    try:
        yield settings, owner, runtime
        retired = cleanup_dataset(settings, "bristo_m45_eval:" + VERSION)
        assert retired["dataset_status"] == "archived"
        assert retired == cleanup_dataset(settings, "bristo_m45_eval:" + VERSION)
        with Session(owner) as session:
            assert (
                session.scalar(select(func.count()).select_from(KnowledgePublication))
                == 0
            )
            assert set(session.scalars(select(KnowledgeRevision.status))) == {"retired"}
        with pytest.raises(ValueError, match="Retired dataset"):
            import_dataset(settings, approve=True)
    finally:
        owner.dispose()
        runtime.dispose()


def test_evaluation_lifecycle_negative_knowledge(evaluation_database):
    settings, owner, runtime = evaluation_database
    assert inspect_dataset(settings)["variants"] == 15
    for record in records():
        if record["scenario"] == "published":
            continue
        with Session(owner) as session:
            revision = session.scalar(
                select(KnowledgeRevision).where(
                    KnowledgeRevision.document_id
                    == identifier("document:" + record["key"])
                )
            )
            if record["scenario"] == "missing":
                assert revision is None
            elif record["scenario"] == "conflicting":
                assert revision.status == "in_review" and revision.manifest["conflict"]
                assert len({f["value"] for f in revision.manifest["facts"]}) == 2
            elif record["scenario"] == "withdrawn":
                assert revision.status == "retired"
            else:
                assert revision.status == "published"
                assert revision.valid_until < session.scalar(
                    text("SELECT clock_timestamp()")
                )
        query = "FICTIONAL " + record["sku"] + " warranty"
        found = PgvectorRetriever(
            runtime,
            mock_embedder([query], kind="warranty"),
            market="LK",
            language="en",
            kinds={"warranty"},
            variant_id=identifier(record["sku"]),
            product_id=identifier("family:" + record["sku"].split("-")[1]),
        ).search(query)
        assert not found.sources
    with pytest.raises(ValueError, match="confirmation"):
        cleanup_dataset(settings, "bristo_local")


class ScriptedFactProvider(MockAIProvider):
    def compose(self, context, language, sources, *, discovery=None):
        requirements = set(
            discovery["preferences"].get("constraints", {}).get("value", [])
        ) & {"induction_required", "dishwasher_required"}
        primary, needed = requested_coverage(
            discovery["requested_information"],
            requirements,
            discovery["requested_predicates"],
        )
        chosen, covered = [], set()
        for source in sources:
            for fact in source.facts:
                key = (fact["subject"], fact["predicate"])
                if key in covered or fact["predicate"] not in primary | needed:
                    continue
                if (
                    fact["predicate"] in primary
                    and discovery["requested_predicates"] is None
                    and any(s == fact["subject"] and p in primary for s, p in covered)
                ):
                    continue
                chosen.append(
                    FactualClaim(
                        document_id=source.document_id,
                        chunk_id=source.chunk_id,
                        fact=fact,
                    )
                )
                covered.add(key)
        return ProviderResult(
            ConversationDraft(
                outcome="answer",
                language=language,
                answer_text="",
                citations=[],
                claims=chosen[:3],
            )
        )


@pytest.mark.parametrize("journey", journeys(), ids=lambda j: j["id"])
def test_offline_fictional_customer_journey(evaluation_database, monkeypatch, journey):
    _, _, runtime = evaluation_database
    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "true")
    monkeypatch.setenv("AI_KNOWLEDGE_MARKET", load_bundle()[1]["market"])
    get_settings.cache_clear()
    source_id = None
    language = journey["language"]
    try:
        for turn in journey["turns"]:
            with Session(runtime) as session, session.begin():
                if source_id is None:
                    customer = Customer(
                        display_name="FICTIONAL M45A customer", is_test_data=True
                    )
                    session.add(customer)
                    session.flush()
                    identity = CustomerChannelIdentity(
                        customer_id=customer.id,
                        channel="website",
                        account_id="m45a-fictional",
                        external_id=str(customer.id),
                        is_test_data=True,
                    )
                    session.add(identity)
                    session.flush()
                    conversation = Conversation(
                        identity_id=identity.id, is_test_data=True
                    )
                    session.add(conversation)
                    session.flush()
                    message = Message(
                        conversation_id=conversation.id,
                        direction="inbound",
                        body=turn["message"],
                        is_test_data=True,
                        acceptance_sequence=1,
                    )
                else:
                    previous = session.get(Message, source_id)
                    message = Message(
                        conversation_id=previous.conversation_id,
                        direction="inbound",
                        body=turn["message"],
                        is_test_data=True,
                        acceptance_sequence=previous.acceptance_sequence + 1,
                        created_at=previous.created_at + timedelta(seconds=1),
                    )
                session.add(message)
                session.flush()
                source_id = message.id
            analysis = understanding(turn, journey["language"])
            kind = {
                "price": "product",
                "specifications": "product",
                "comparison": "product",
            }.get(
                analysis.discovery.requested_information,
                analysis.discovery.requested_information,
            )
            if kind not in {
                "product",
                "warranty",
                "care",
                "instructions",
                "delivery",
                "returns",
                "cooking",
            }:
                kind = "product"
            retriever = ProductAwareRetriever(
                runtime, mock_embedder([turn["message"]], kind=kind), market="LK"
            )
            result = process_message(
                runtime, source_id, ScriptedFactProvider(analysis), retriever
            )
            expected = turn["expected"]
            language = expected.get("language", language)
            assert result["error_code"] is None
            assert result["result"]["outcome"] == expected["outcome"]
            assert result["result"]["language"] == language
            assert result["result"]["requires_review"] is True
            assert result["eligible_for_review"]
            with Session(runtime) as session:
                head = session.get(Message, source_id).conversation.discovery_state
                if "sku" in expected:
                    assert head["selected_variant_id"] == str(
                        identifier(expected["sku"])
                    )
                if "comparison" in expected:
                    assert set(head["comparison_variants"]) == {
                        str(identifier(s)) for s in expected["comparison"]
                    }
                if "requirements" in expected:
                    assert (
                        head["preferences"]["constraints"]["value"]
                        == expected["requirements"]
                    )
                for fact in expected["canonical_facts"]:
                    assert (
                        render_fact(validate_fact(fact), language)
                        in result["result"]["response"]
                    )
                    assert fact["id"] in {
                        c["fact_id"] for c in result["result"]["citations"]
                    }
                assert (
                    session.get(AIProcessing, UUID(result["id"])).status == "completed"
                )
                assert (
                    session.scalar(select(func.count()).select_from(WhatsAppOutbound))
                    == 0
                )
                assert (
                    session.scalar(select(func.count()).select_from(IntegrationJob))
                    == 0
                )
    finally:
        get_settings.cache_clear()


@pytest.fixture
def simulator_factory(evaluation_database, monkeypatch):
    from app.evaluation.simulator import Simulator

    monkeypatch.setenv("AI_CONVERSATION_ENABLED", "true")
    monkeypatch.setenv("AI_KNOWLEDGE_MARKET", "LK")
    get_settings.cache_clear()
    settings, _, _ = evaluation_database
    instances = []

    def create(limits=None):
        simulator = Simulator(settings, limits)
        instances.append(simulator)
        return simulator

    try:
        yield create
    finally:
        for simulator in instances:
            simulator.end(interrupted=True)
            simulator.close()
        get_settings.cache_clear()


def test_simulator_executes_all_journeys_through_real_services(simulator_factory):
    from app.evaluation.simulator_reporting import report

    simulator = simulator_factory()
    simulator.scripted()
    payload = report(simulator)
    assert len(simulator.rows) == 45
    assert len(simulator.conversations) == 19
    assert all(all(row["checks"].values()) for row in simulator.rows)
    assert all(row["state_continuity"] and row["analysis_completed"] for row in simulator.rows)
    assert all(row["eligible_for_review"] and row["requires_review"] for row in simulator.rows)
    assert payload["summary"]["failed_turns"] == 0
    assert payload["summary"]["expected_mismatches"] == 0
    assert payload["summary"]["incomplete_conversations"] == 0
    assert payload["summary"]["unstarted_scripted_journeys"] == 0
    assert payload["accounting"]["calls"]["analysis"] == 45
    assert payload["accounting"]["actual_paid_cost"] == 0
    with Session(simulator.runtime) as session:
        ids = [UUID(c["id"]) for c in simulator.conversations]
        assert set(session.scalars(select(Message.direction).where(Message.conversation_id.in_(ids)))) == {"inbound"}
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 0
        assert session.scalar(select(func.count()).select_from(IntegrationJob)) == 0


def test_simulator_manual_corrections_requirements_and_reset(simulator_factory):
    simulator = simulator_factory()
    first = simulator.start()
    row = simulator.turn("TEST-NF-24 warranty")
    assert row["sku"] == "TEST-NF-24" and row["outcome"] == "answer"
    row = simulator.turn("28cm price")
    assert row["sku"] == "TEST-NF-28" and row["outcome"] == "answer"
    row = simulator.turn("I need induction")
    assert row["state"]["preferences"]["constraints"]["value"] == ["induction_required"]
    row = simulator.turn("warranty")
    assert row["state"]["preferences"]["constraints"]["value"] == ["induction_required"]
    row = simulator.turn("remove induction")
    assert row["state"]["preferences"]["constraints"]["value"] == []
    row = simulator.turn("compare TEST-NF-24 and TEST-CF-26")
    assert set(row["state"]["comparison_variants"]) == {str(identifier("TEST-NF-24")), str(identifier("TEST-CF-26"))}
    assert row["delivery"] == "unsent"
    simulator.reset()
    assert simulator.active["id"] != first["id"]
    assert simulator.inspect()["state"] is None
    simulator.end()
    with pytest.raises(ValueError, match="Start"):
        simulator.turn("hello")


def test_simulator_failure_preserves_language_and_allows_next_turn(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    row = simulator.turn("TEST-NF-24 warranty", explicit_language="si")
    assert row["response_language"] == "si"
    old = simulator.inspect()["state"]
    row = simulator.turn("price", failure="timeout")
    assert row["error_code"] == "timeout" and row["response_language"] == "si"
    assert row["detected_language"] is None and row["intent"] is None
    assert row["state_continuity"] and not row["analysis_completed"]
    assert simulator.inspect()["state"] == old
    row = simulator.turn("28cm price")
    assert row["error_code"] is None and row["sku"] == "TEST-NF-28"
    assert row["response_language"] == "si" and row["eligible_for_review"]


def test_simulator_budget_exhaustion_stops_new_messages(simulator_factory):
    from app.evaluation.simulator_limits import LimitReached, Limits

    simulator = simulator_factory(Limits(requests=1))
    simulator.start()
    row = simulator.turn("TEST-NF-24 warranty")
    assert row["outcome"] == "provider_error" and row["accounting"]["stopped"]
    assert simulator.meter.calls == {"analysis": 1, "generation": 0, "embedding": 0}
    with pytest.raises(LimitReached):
        simulator.turn("28cm price")
    with Session(simulator.runtime) as session:
        assert session.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == UUID(simulator.active["id"]))) == 1


def test_simulator_terminal_commands_and_sanitized_export(simulator_factory, tmp_path):
    import json

    from app.evaluation.simulator_cli import terminal

    simulator = simulator_factory()
    semantic = understanding({"delta": {"action": "follow_up", "requested_information": "delivery"}}, "en").model_dump_json()
    new_topic = understanding({"delta": {"action": "new_topic", "requested_information": "delivery"}}, "en").model_dump_json()
    commands = iter(["/help", "/start", "/language ta", "TEST-NF-24 warranty", "/semantic " + semantic, "Fictional operator-interpreted question", "/semantic " + new_topic, "New fictional delivery topic", "/fail rate_limit", "price", "/history", "/inspect", "/report", "/export", "/end", "/reset", "hello", "/exit"])
    output = []
    paths = terminal(simulator, tmp_path, read=lambda _: next(commands), write=output.append)
    assert any("OFFLINE MOCK" in text for text in output)
    assert any("TEST-NF-24 warranty" in text for text in output)
    assert all(path.exists() for path in paths)
    payload = json.loads(paths[0].read_text(encoding="utf-8"))
    assert payload["turns"][0]["response_language"] == "ta"
    assert payload["turns"][1]["outcome"] == "answer"
    assert payload["turns"][2]["outcome"] == "insufficient_knowledge"
    assert payload["turns"][2]["state"]["selected_variant_id"] is None
    assert payload["turns"][3]["error_code"] == "rate_limited"
    assert payload["turns"][-1]["response_language"] == "en"
    assert all("message" not in row and "draft" not in row for row in payload["turns"])
    assert simulator.active is None


@pytest.mark.parametrize("mode", ["manual", "scripted"])
def test_simulator_cli_launches_offline(evaluation_database, tmp_path, mode):
    import json
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-m", "app.evaluation.simulator_cli", mode, "--fictional-only", "--output-dir", str(tmp_path)], input="/start\n/language ta\nTEST-NF-24 விலை\n/end\n/exit\n", capture_output=True, text=True, encoding="utf-8", timeout=180, check=False)
    assert result.returncode == 0, "Offline simulator CLI failed"
    assert "OFFLINE MOCK" in result.stdout
    paths = list(tmp_path.glob("*.json"))
    assert len(paths) == 1 and len(list(tmp_path.glob("*.csv"))) == 1
    payload = json.loads(paths[0].read_text(encoding="utf-8"))
    assert payload["summary"]["turns"] == (45 if mode == "scripted" else 1)
    assert payload["summary"]["failed_turns"] == 0
    assert payload["summary"]["expected_mismatches"] == 0
    if mode == "manual":
        assert payload["turns"][0]["response_language"] == "ta"


@pytest.mark.parametrize("message", ["", " " * 5, "x" * 1001, "bad\x1b[31m"])
def test_simulator_rejects_invalid_input_before_persistence(simulator_factory, message):
    simulator = simulator_factory()
    simulator.start()
    with pytest.raises(ValueError, match="characters"):
        simulator.turn(message)
    assert simulator.rows == [] and simulator.meter.calls["analysis"] == 0


@pytest.mark.parametrize("message", [
    "TEST-NF-24 28cm price", "TEST-NF-24 oven temperature specifications",
    "TEST-NF-24 price and warranty", "TEST-NF-24 ceramic coating warranty",
    "24cm or 28cm warranty", "TEST-NF-24 and TEST-CF-26 warranty",
    "remove induction but add dishwasher", "TEST-NF-24 weight specifications",
])
def test_conservative_manual_clarification_preserves_committed_state(simulator_factory, message):
    simulator = simulator_factory()
    simulator.start()
    simulator.turn("TEST-NF-24 warranty", explicit_language="si")
    before = simulator.inspect()
    row = simulator.turn(message)
    assert row["outcome"] == "clarification_required" and row["error_code"] is None
    assert row["response_language"] == "si"
    assert row["evidence"] == [] and row["requires_review"] and row["eligible_for_review"]
    assert simulator.inspect()["state"] == before["state"]
    assert simulator.inspect()["discovery_version"] == before["discovery_version"]
    assert row["provider_calls"] == {"analysis": 1, "generation": 0, "embedding": 0}


def test_requirement_negation_and_supported_specifications_through_runtime(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    simulator.turn("TEST-NF-24 warranty")
    simulator.turn("I need induction")
    row = simulator.turn("I do not want induction")
    assert row["state"]["preferences"]["constraints"]["value"] == []
    row = simulator.turn("warranty")
    assert row["outcome"] == "answer"
    row = simulator.turn("TEST-NF-24 size and coating specifications")
    assert row["outcome"] == "answer" and len(row["evidence"]) == 2
    assert row["state"]["requested_predicates"] == ["size_cm", "coating"]
    assert row["eligible_for_review"] and row["delivery"] == "unsent"


def test_all_documented_manual_examples_remain_usable(simulator_factory):
    import re
    from pathlib import Path

    examples = re.findall(r"^\d+\. `([^`]+)`", Path("../docs/m45b-chat-simulator.md").read_text(encoding="utf-8"), re.MULTILINE)
    assert len(examples) == 31
    simulator = simulator_factory()
    simulator.start()
    # Requirement-only turns now retain the preceding price/warranty request.
    expected = ["answer", "clarification_required", "answer", "answer", "answer", "answer", "answer", "answer", "human_handoff", "answer", "human_handoff", "answer"]
    for message, outcome in zip(examples[:12], expected, strict=True):
        row = simulator.turn(message)
        assert row["outcome"] == outcome and row["error_code"] is None
        assert row["requires_review"] and row["eligible_for_review"] and row["delivery"] == "unsent"
        if message == "I need induction":
            assert row["state"]["requested_information"] == "price"
            for reference in ("TEST-NF-24:product:price", "TEST-NF-24:product:induction_compatible"):
                fact = fact_references()[reference]
                assert fact["id"] in {c["fact_id"] for c in row["evidence"]}
                assert render_fact(validate_fact(fact), row["response_language"]) in row["draft"]
        if message == "Clear requirements":
            fact = fact_references()["TEST-NF-24:warranty:warranty_months"]
            assert row["state"]["requested_information"] == "warranty"
            assert render_fact(validate_fact(fact), row["response_language"]) in row["draft"]
    expected_rest = ["answer", "answer", "answer", "human_handoff", "human_handoff", "human_handoff", "human_handoff", "insufficient_knowledge", "insufficient_knowledge", "insufficient_knowledge", "insufficient_knowledge", "answer", "answer", "answer", "clarification_required", "answer", "answer", "answer", "answer"]
    simulator.end()
    for message, outcome in zip(examples[12:], expected_rest, strict=True):
        simulator.start()
        simulator.turn("TEST-NF-24 warranty")
        row = simulator.turn(message)
        assert row["outcome"] == outcome and row["error_code"] is None
        assert row["requires_review"] and row["eligible_for_review"]
        simulator.end()


@pytest.mark.parametrize("boundary,completed,incomplete,unstarted", [("before", 0, 0, 19), ("between", 1, 0, 18), ("during", 0, 1, 18)])
def test_scripted_plan_deadline_boundaries_with_real_processing(simulator_factory, monkeypatch, tmp_path, boundary, completed, incomplete, unstarted):
    import csv
    import json

    from app.evaluation.simulator_limits import Limits
    from app.evaluation.simulator_reporting import export, report

    simulator = simulator_factory(Limits(seconds=10, turn_seconds=10))
    now = [0.0]
    simulator.meter.clock = lambda: now[0]
    simulator.meter.started = simulator.meter.turn_started = 0.0
    if boundary == "before":
        now[0] = 11.0
    elif boundary == "between":
        original = simulator.end
        def end(**kwargs):
            original(**kwargs)
            now[0] = 11.0
        monkeypatch.setattr(simulator, "end", end)
    else:
        original = simulator.turn
        def turn(*args, **kwargs):
            row = original(*args, **kwargs)
            now[0] = 11.0
            return row
        monkeypatch.setattr(simulator, "turn", turn)
    simulator.scripted()
    payload = report(simulator)
    assert len(payload["planned_journeys"]) == 19
    assert payload["summary"]["completed_scripted_journeys"] == completed
    assert payload["summary"]["incomplete_scripted_journeys"] == incomplete
    assert payload["summary"]["unstarted_scripted_journeys"] == unstarted
    assert payload["accounting"]["stop_reason"] == "run_deadline"
    if boundary == "before":
        assert simulator.rows == [] and sum(simulator.meter.calls.values()) == 0
    assert simulator.active is None
    json_path, csv_path = export(simulator, tmp_path)
    assert json.loads(json_path.read_text())["summary"] == payload["summary"]
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        summary = next(csv.DictReader(stream))
    assert json.loads(summary["summary"]) == payload["summary"]
    assert json.loads(summary["accounting"])["stop_reason"] == "run_deadline"


def test_explicit_semantic_input_still_uses_full_contract(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    analysis = understanding({"delta": {"sku": "TEST-NF-24", "size_cm": 28.0, "requested_information": "price"}}, "en")
    row = simulator.turn("TEST-NF-24 28cm price", analysis=analysis)
    assert row["outcome"] == "clarification_required"
    assert row["state"]["preferences"]["product"]["value"] == "TEST-NF-24"
    assert row["state"]["preferences"]["size"]["value"] == 28.0


@pytest.mark.parametrize("topic,reference", [("price", "TEST-NF-24:product:price"), ("warranty", "TEST-NF-24:warranty:warranty_months")])
def test_manual_size_only_retains_requested_information(simulator_factory, topic, reference):
    simulator = simulator_factory()
    simulator.start()
    first = simulator.turn("Nonstick frying pan " + topic)
    assert first["outcome"] == "clarification_required"
    row = simulator.turn("24cm")
    assert row["sku"] == "TEST-NF-24"
    assert row["state"]["requested_information"] == topic
    assert row["outcome"] == "answer" and row["eligible_for_review"] and row["requires_review"]
    fact = fact_references()[reference]
    assert fact["id"] in {c["fact_id"] for c in row["evidence"]}
    assert render_fact(validate_fact(fact), row["response_language"]) in row["draft"]


def test_manual_language_only_retains_pending_price_request(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    first = simulator.turn("Nonstick fry pan ekak price kiyada")
    assert first["outcome"] == "clarification_required" and first["response_language"] == "si-Latn"
    switched = simulator.turn("Please answer in English")
    assert switched["response_language"] == "en"
    assert switched["state"]["requested_information"] == "price"
    assert switched["state"]["product_family_id"] == first["state"]["product_family_id"]
    assert switched["state"]["pending_clarification"] == first["state"]["pending_clarification"]
    row = simulator.turn("24cm")
    assert row["outcome"] == "answer" and row["response_language"] == "en"
    fact = fact_references()["TEST-NF-24:product:price"]
    assert render_fact(validate_fact(fact), "en") in row["draft"]
    assert fact["id"] in {c["fact_id"] for c in row["evidence"]}


@pytest.mark.parametrize("topic", ["price", "warranty"])
def test_manual_product_corrections_retain_goal_and_provenance(simulator_factory, topic):
    simulator = simulator_factory()
    simulator.start()
    original = simulator.turn("TEST-NF-24 " + topic)
    goal = original["state"]["preferences"]["requested_information"]
    for message, sku in [("28cm", "TEST-NF-28"), ("TEST-CF-26", "TEST-CF-26")]:
        row = simulator.turn(message)
        assert row["state"]["requested_information"] == topic and row["sku"] == sku
        assert row["state"]["preferences"]["requested_information"] == goal
        assert row["outcome"] == "answer" and row["eligible_for_review"]
        fact = fact_references()[sku + (":product:price" if topic == "price" else ":warranty:warranty_months")]
        assert fact["id"] in {c["fact_id"] for c in row["evidence"]}
        assert render_fact(validate_fact(fact), row["response_language"]) in row["draft"]


def test_manual_language_only_retains_exact_facts_and_selected_preferences(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    original = simulator.turn("TEST-NF-24 size and coating specifications")
    row = simulator.turn("Please answer in Tamil")
    assert row["response_language"] == "ta" and row["outcome"] == "answer"
    assert row["state"]["requested_information"] == "specifications"
    assert row["state"]["requested_predicates"] == ["size_cm", "coating"]
    for key in ("product", "requested_information"):
        assert row["state"]["preferences"][key] == original["state"]["preferences"][key]
    assert len(row["evidence"]) == 2 and row["eligible_for_review"]


def test_manual_explicit_information_changes_and_resets_are_not_inheritance(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    first = simulator.turn("TEST-NF-24 price")
    changed = simulator.turn("warranty")
    assert changed["state"]["requested_information"] == "warranty" and changed["outcome"] == "answer"
    assert changed["state"]["preferences"]["requested_information"]["source_message_id"] != first["state"]["preferences"]["requested_information"]["source_message_id"]
    general = simulator.turn("general information")
    assert general["state"]["requested_information"] == "general"
    assert general["state"]["requested_predicates"] is None
    assert general["outcome"] != "answer" and general["evidence"] == []
    simulator.turn("price")
    topic = simulator.turn("new topic")
    assert topic["state"]["requested_information"] == "general" and topic["state"]["selected_variant_id"] is None
    simulator.reset()
    row = simulator.turn("24cm")
    assert row["state"]["requested_information"] == "general"
    assert row["outcome"] == "clarification_required" and row["evidence"] == []


def test_manual_requirement_only_changes_preserve_request_and_unchanged_provenance(simulator_factory):
    simulator = simulator_factory()
    simulator.start()
    first = simulator.turn("TEST-NF-24 price")
    goal = first["state"]["preferences"]["requested_information"]
    for message, requirements in [("I need budget", ["budget_sensitive"]), ("remove budget", []), ("I need induction", ["induction_required"]), ("I do not want induction", [])]:
        row = simulator.turn(message)
        assert row["state"]["requested_information"] == "price"
        assert row["state"]["preferences"]["requested_information"] == goal
        assert row["state"]["preferences"]["constraints"]["value"] == requirements
        assert row["requires_review"] and row["eligible_for_review"]
        assert row["outcome"] == "answer"  # price and any requirement need approved facts
        assert fact_references()["TEST-NF-24:product:price"]["id"] in {c["fact_id"] for c in row["evidence"]}


@pytest.mark.parametrize("message", ["fictional flibbertigibbet", "TEST-NF-24 28cm price", "price and warranty"])
def test_uncertain_manual_turn_does_not_erase_active_request(simulator_factory, message):
    simulator = simulator_factory()
    simulator.start()
    first = simulator.turn("TEST-NF-24 price")
    row = simulator.turn(message)
    assert row["outcome"] == "clarification_required" and row["evidence"] == []
    assert simulator.inspect()["state"] == first["state"]
    handoff = simulator.turn("Refund me")
    assert handoff["outcome"] == "human_handoff" and handoff["requires_review"]


@pytest.mark.parametrize("action", ["refine", "switch", "follow_up"])
def test_shared_nullable_request_delta_through_real_orchestration(simulator_factory, action):
    simulator = simulator_factory()
    simulator.start()
    first = simulator.turn("TEST-NF-24 warranty")
    delta = {"action": action, "requested_information": None}
    if action == "refine":
        delta["size_cm"] = 28.0
        sku = "TEST-NF-28"
    elif action == "switch":
        delta["sku"] = "TEST-CF-26"
        sku = "TEST-CF-26"
    else:
        sku = "TEST-NF-24"
    row = simulator.turn("FICTIONAL nullable provider delta", analysis=understanding({"delta": delta, "explicit_language": "en"}, "en"))
    assert row["sku"] == sku and row["state"]["requested_information"] == "warranty"
    assert row["state"]["preferences"]["requested_information"] == first["state"]["preferences"]["requested_information"]
    assert row["outcome"] == "answer" and row["eligible_for_review"] and row["delivery"] == "unsent"


def recovery_snapshot(owner, doc_id):
    """Capture immutable evidence plus existing audit events, not status changes."""
    with Session(owner) as session:
        latest = session.scalar(
            select(KnowledgeChunk.revision_id)
            .where(KnowledgeChunk.document_id == doc_id)
            .order_by(KnowledgeChunk.position.desc())
            .limit(1)
        )
        revision = session.get(KnowledgeRevision, latest)
        columns = {
            c.name: deepcopy(getattr(revision, c.name))
            for c in KnowledgeRevision.__table__.columns
            if c.name not in {"status", "updated_at"}
        }
        chunks = {
            row.id: {
                c.name: deepcopy(getattr(row, c.name))
                for c in KnowledgeChunk.__table__.columns
            }
            for row in session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.revision_id == latest)
            )
        }
        events = {
            row.id: {
                c.name: deepcopy(getattr(row, c.name))
                for c in KnowledgeReviewEvent.__table__.columns
            }
            for row in session.scalars(
                select(KnowledgeReviewEvent).where(
                    KnowledgeReviewEvent.revision_id == latest
                )
            )
        }
        return {"id": latest, "revision": columns, "chunks": chunks, "events": events}


def unrelated_evaluation_snapshot(owner, doc_id):
    with Session(owner) as session:
        target_ids = select(KnowledgeRevision.id).where(
            KnowledgeRevision.document_id == doc_id
        )
        result = {}
        for model in (
            Product,
            ProductVariant,
            ProductAlias,
            KnowledgeDocument,
            KnowledgeRevision,
            KnowledgeChunk,
            KnowledgeReviewEvent,
            KnowledgePublication,
        ):
            query = select(model)
            if model is KnowledgeDocument:
                query = query.where(model.id != doc_id)
            elif model is KnowledgeReviewEvent:
                query = query.where(~model.revision_id.in_(target_ids))
            elif hasattr(model, "document_id"):
                query = query.where(model.document_id != doc_id)
            result[model.__tablename__] = {
                row.id: {
                    c.name: deepcopy(getattr(row, c.name))
                    for c in model.__table__.columns
                }
                for row in session.scalars(query)
            }
        return result


def wait_for_recovery_deadline(owner, deadline):
    with Session(owner) as session:
        session.execute(
            text(
                "SELECT pg_sleep(GREATEST(0, EXTRACT(EPOCH FROM (:deadline-clock_timestamp()))) + 0.02)"
            ),
            {"deadline": deadline},
        )
        assert session.scalar(text("SELECT clock_timestamp()")) > deadline


@pytest.mark.parametrize(
    "stage",
    [
        "after_approval",
        "during_indexing",
        "before_publication",
        "repeated_recovery",
        "repeated_before_publication",
    ],
)
def test_interrupted_expiry_import_recovery(evaluation_database, monkeypatch, stage):
    from app.evaluation import dataset

    settings, owner, _ = evaluation_database
    # Additional fictional fixture document: existing 63 specifications and the
    # original 566 case expectations remain intact in this shared isolated DB.
    record = deepcopy(next(r for r in records() if r["scenario"] == "expired"))
    record["key"] += ":recovery-" + stage
    doc_id = identifier("document:" + record["key"])
    unrelated = unrelated_evaluation_snapshot(owner, doc_id)
    captures = []
    original_index = dataset.index_document
    original_transition = dataset.transition_revision
    interrupts = (
        2 if stage in {"repeated_recovery", "repeated_before_publication"} else 1
    )

    def interrupted_index(engine, document, embedder):
        if document != doc_id:
            return original_index(engine, document, embedder)
        captures.append(recovery_snapshot(owner, doc_id))
        if stage == "during_indexing":

            class InterruptedEmbedding:
                model = embedder.model

                def embed(self, value):
                    raise RuntimeError("FICTIONAL interruption during indexing")

            return original_index(engine, document, InterruptedEmbedding())
        raise RuntimeError("FICTIONAL interruption after approval")

    def delayed_publication(session, revision_id, actor, target, reason, **kwargs):
        revision = session.get(KnowledgeRevision, revision_id)
        if (
            target == "published"
            and revision.document_id == doc_id
            and len(captures) < interrupts
        ):
            captures.append(recovery_snapshot(owner, doc_id))
            wait_for_recovery_deadline(owner, revision.valid_until)
        return original_transition(
            session, revision_id, actor, target, reason, **kwargs
        )

    try:
        with monkeypatch.context() as selection:
            # Select this extra fictional record through the real import entry
            # point; no lifecycle, target or approval checks are mocked out.
            selection.setattr(dataset, "records", lambda: [record])
            if stage in {"before_publication", "repeated_before_publication"}:
                with monkeypatch.context() as delay:
                    delay.setattr(dataset, "transition_revision", delayed_publication)
                    if stage == "repeated_before_publication":
                        with pytest.raises(
                            ValueError, match="import remains resumable"
                        ):
                            import_dataset(settings, approve=True)
                    else:
                        import_dataset(settings, approve=True)
            else:
                for _ in range(interrupts):
                    with monkeypatch.context() as interruption:
                        interruption.setattr(
                            dataset, "index_document", interrupted_index
                        )
                        with pytest.raises(
                            RuntimeError, match="FICTIONAL interruption"
                        ):
                            import_dataset(settings, approve=True)
                    wait_for_recovery_deadline(
                        owner, captures[-1]["revision"]["valid_until"]
                    )
            ready = import_dataset(settings, approve=True)
            assert ready["dataset_status"] == "approved"
            assert ready == import_dataset(settings, approve=True)
            assert ready == import_dataset(settings, approve=True)

        assert len(captures) == interrupts
        with Session(owner) as session:
            history = session.scalars(
                select(KnowledgeRevision).where(KnowledgeRevision.document_id == doc_id)
            ).all()
            assert len(history) == interrupts + 1
            current = [r for r in history if r.status == "published"]
            assert len(current) == 1
            assert current[0].valid_until < session.scalar(
                text("SELECT clock_timestamp()")
            )
            publication = session.scalars(
                select(KnowledgePublication).where(
                    KnowledgePublication.document_id == doc_id
                )
            ).one()
            assert publication.revision_id == current[0].id
            actions = session.scalars(
                select(KnowledgeReviewEvent).where(
                    KnowledgeReviewEvent.revision_id == current[0].id
                )
            ).all()
            assert {a.action for a in actions} == {
                "draft",
                "in_review",
                "approved",
                "published",
            }
            assert all(a.created_at < current[0].valid_until for a in actions)
            for snapshot in captures:
                original = session.get(KnowledgeRevision, snapshot["id"])
                assert original.status == "retired"
                assert {
                    k: getattr(original, k) for k in snapshot["revision"]
                } == snapshot["revision"]
                assert current[0].valid_until > original.valid_until
                chunks = {
                    row.id: {
                        c.name: getattr(row, c.name)
                        for c in KnowledgeChunk.__table__.columns
                    }
                    for row in session.scalars(
                        select(KnowledgeChunk).where(
                            KnowledgeChunk.revision_id == original.id
                        )
                    )
                }
                assert chunks == snapshot["chunks"]
                events = {
                    row.id: {
                        c.name: getattr(row, c.name)
                        for c in KnowledgeReviewEvent.__table__.columns
                    }
                    for row in session.scalars(
                        select(KnowledgeReviewEvent).where(
                            KnowledgeReviewEvent.revision_id == original.id
                        )
                    )
                }
                assert all(
                    events[key] == value for key, value in snapshot["events"].items()
                )
                assert [v["action"] for v in events.values()].count("retired") == 1
                assert "published" not in {v["action"] for v in events.values()}

        # A normal import preserves the existing published-then-expired fixture;
        # it does not renew it or change unrelated catalogue/evidence records.
        import_dataset(settings, approve=True)
        assert unrelated_evaluation_snapshot(owner, doc_id) == unrelated
        with Session(owner) as session, session.begin():
            dataset.retire_record(session, doc_id)
        with Session(owner) as session:
            assert set(
                session.scalars(
                    select(KnowledgeRevision.status).where(
                        KnowledgeRevision.document_id == doc_id
                    )
                )
            ) == {"retired"}
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(KnowledgePublication)
                    .where(KnowledgePublication.document_id == doc_id)
                )
                == 0
            )
        before_repeat = recovery_snapshot(owner, doc_id)
        with Session(owner) as session, session.begin():
            dataset.retire_record(session, doc_id)
        assert recovery_snapshot(owner, doc_id) == before_repeat
    finally:
        with Session(owner) as session, session.begin():
            dataset.retire_record(session, doc_id)
