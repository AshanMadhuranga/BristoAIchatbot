"""Offline controls and fictional workflows; real adapters, never real HTTP."""

import csv
import json
import os
import subprocess
import sys
import time

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.evaluation.benchmarks import fact_references, journeys, understanding
from app.evaluation.real_config import (
    RealEnvironment,
    offline_settings,
)
from app.evaluation.real_dataset import index_prepared, inspect, prepare
from app.evaluation.real_environment import engine_for, setup
from app.evaluation.real_ledger import EvaluationStopped, Ledger, Manifest
from app.evaluation.real_provider import MockSession, ProfileEmbedding
from app.evaluation.real_reporting import csv_safe, export, report
from app.evaluation.real_runner import RealRunner
from app.evaluation.simulator_provider import FactProvider
from app.integrations.ai import AIProviderError, Source
from app.models.domain import Message, WhatsAppOutbound
from app.services.fact_grounding import render_fact, validate_fact

ADMIN = "postgresql+psycopg://bristo_m45c_owner:fictional-owner@127.0.0.1:5547/bristo_m45c_eval"
RUNTIME = "postgresql+psycopg://bristo_runtime:fictional-runtime@127.0.0.1:5547/bristo_m45c_eval"


@pytest.mark.parametrize(
    "old,new",
    [
        ("bristo_m45c_eval", "bristo_local"),
        ("bristo_m45c_eval", "bristo_m45_eval"),
        ("5547", "5545"),
        ("5547", "5546"),
        ("127.0.0.1", "example.invalid"),
        ("bristo_runtime", "postgres"),
        ("postgresql+psycopg", "sqlite"),
    ],
)
def test_profile_rejects_wrong_target(old, new):
    with pytest.raises(ValidationError):
        RealEnvironment(runtime_database_url=RUNTIME.replace(old, new))


def test_credentials_and_no_private_fallback():
    with pytest.raises(ValidationError):
        RealEnvironment(
            runtime_database_url=RUNTIME,
            admin_database_url=ADMIN.replace("fictional-owner", "fictional-runtime"),
        )
    profile = RealEnvironment(runtime_database_url=RUNTIME, admin_database_url=ADMIN)
    assert "fictional-owner" not in repr(profile)
    assert offline_settings().openai_api_key is None
    assert offline_settings().database_url is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("paid_approved", True),
        ("dimensions", 3072),
        ("retries", 1),
        ("tokens", 1),
        ("spending_microusd", 1),
        ("request_seconds", 60),
        ("tokenizer", "guess"),
    ],
)
def test_invalid_manifests_fail_closed(field, value):
    values = {field: value}
    if field == "request_seconds":
        values["turn_seconds"] = 30
    with pytest.raises(ValidationError):
        Manifest(**values)


def payload(manifest):
    return {"model": manifest.model, "max_output_tokens": manifest.output_tokens}


def test_reservation_crash_resume_and_duplicate_owner(tmp_path):
    path = tmp_path / "ledger.sqlite"
    manifest = Manifest()
    ledger = Ledger(path, manifest)
    ledger.reserve("responses", payload(manifest))
    with pytest.raises(ValueError):
        Ledger(path, manifest)
    ledger.close()
    resumed = Ledger(path, manifest)
    try:
        assert resumed.snapshot()["attempts"][0]["state"] == "unknown"
        assert resumed.snapshot()["unknown_reserved_microusd"] > 0
        with pytest.raises(EvaluationStopped):
            resumed.reserve("responses", payload(manifest))
    finally:
        resumed.close()
    with pytest.raises(ValueError):
        Ledger(path, Manifest(model="different-unapproved-model"))


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        {"input_tokens": -1},
        {"input_tokens": True, "output_tokens": 1},
        {"input_tokens": 10000000, "output_tokens": 1},
    ],
)
def test_unknown_or_impossible_usage_stops(tmp_path, usage):
    ledger = Ledger(tmp_path / "x.sqlite", Manifest())
    try:
        attempt = ledger.reserve("responses", payload(ledger.manifest))
        with pytest.raises(EvaluationStopped):
            ledger.finish(attempt, {"usage": usage}, 0.1)
        assert ledger.snapshot()["unknown_reserved_microusd"] > 0
    finally:
        ledger.close()


@pytest.mark.parametrize("boundary", ["attempt", "token", "spend", "run", "turn"])
def test_limits_stop_before_next_attempt(tmp_path, boundary):
    manifest = Manifest(attempts=1 if boundary == "attempt" else 300)
    now = [0.0]
    ledger = Ledger(
        tmp_path / "x.sqlite", manifest, clock=lambda: now[0], wall=lambda: 0
    )
    try:
        first = ledger.reserve("responses", payload(manifest))
        ledger.finish(first, {"usage": {"input_tokens": 1, "output_tokens": 1}}, 0.1)
        if boundary == "token":
            ledger.db.execute("UPDATE attempts SET input_actual=?", (manifest.tokens,))
        elif boundary == "spend":
            ledger.db.execute(
                "UPDATE attempts SET cost_actual=?", (manifest.admitted_spend,)
            )
        elif boundary == "run":
            now[0] = manifest.seconds
        elif boundary == "turn":
            now[0] = manifest.turn_seconds
        with pytest.raises(EvaluationStopped):
            ledger.reserve("responses", payload(manifest))
        assert len(ledger.snapshot()["attempts"]) == 1
    finally:
        ledger.close()


def test_non_mock_transport_and_raw_network_cannot_be_enabled(tmp_path):
    ledger = Ledger(tmp_path / "x.sqlite", Manifest())
    try:
        with pytest.raises(ValueError):
            MockSession(ledger, None)
        assert ledger.snapshot()["actual_paid_cost"] == 0
    finally:
        ledger.close()


@pytest.mark.parametrize(
    "mode", ["timeout", "http_error", "missing_usage", "bad_vector"]
)
def test_attempt_failures_are_durable_without_retries(tmp_path, mode):
    manifest = Manifest(request_seconds=0.05, turn_seconds=1)
    ledger = Ledger(tmp_path / "x.sqlite", manifest)
    calls = []

    def handler(request):
        calls.append(1)
        if mode == "timeout":
            time.sleep(0.15)
        if mode == "http_error":
            return httpx.Response(429)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"embedding": [1] if mode == "bad_vector" else [1.0] + [0.0] * 1535}
                ],
                "usage": {} if mode == "missing_usage" else {"prompt_tokens": 1},
            },
        )

    try:
        embedder = ProfileEmbedding(MockSession(ledger, httpx.MockTransport(handler)))
        with pytest.raises(AIProviderError):
            embedder.embed("FICTIONAL query")
        assert len(calls) == 1 and len(ledger.snapshot()["attempts"]) == 1
        assert ledger.snapshot()["attempts"][0]["state"] == (
            "complete" if mode == "bad_vector" else "unknown"
        )
    finally:
        ledger.close()


def test_profile_cache_and_ledger_content_sanitization(tmp_path):
    ledger = Ledger(tmp_path / "x.sqlite", Manifest())
    try:
        embedder = ProfileEmbedding(
            MockSession(
                ledger,
                httpx.MockTransport(
                    lambda request: httpx.Response(
                        200,
                        json={
                            "data": [{"embedding": [1.0] + [0.0] * 1535}],
                            "usage": {"prompt_tokens": 1},
                        },
                    )
                ),
            )
        )
        embedder.embed("FICTIONAL private sample")
        embedder.embed("FICTIONAL private sample")
        assert len(ledger.snapshot()["attempts"]) == 1
        assert embedder.model.startswith("offline-http:")
        assert "private sample" not in json.dumps(ledger.snapshot())
    finally:
        ledger.close()
    resumed = Ledger(tmp_path / "x.sqlite", Manifest())
    try:
        embedder = ProfileEmbedding(
            MockSession(
                resumed,
                httpx.MockTransport(
                    lambda request: pytest.fail(
                        "Durable vector recovery must not request it again"
                    )
                ),
            )
        )
        embedder.embed("FICTIONAL private sample")
        assert len(resumed.snapshot()["attempts"]) == 1
        assert embedder.cache_hits == 1
    finally:
        resumed.close()


def test_process_crash_keeps_attempt_and_blocks_resume(tmp_path):
    path = tmp_path / "crash.sqlite"
    child_env = os.environ.copy()
    child_env["BRISTO_LEDGER_TEST_PATH"] = str(path)
    code = "import os; from app.evaluation.real_ledger import Ledger,Manifest; m=Manifest(); l=Ledger(os.environ['BRISTO_LEDGER_TEST_PATH'],m); l.reserve('responses',{'model':m.model,'max_output_tokens':m.output_tokens}); os._exit(0)"
    subprocess.run(
        [sys.executable, "-c", code], env=child_env, check=True, capture_output=True
    )
    ledger = Ledger(path, Manifest())
    try:
        assert ledger.snapshot()["stop_reason"] == "unknown_usage"
        assert len(ledger.snapshot()["attempts"]) == 1
        assert ledger.snapshot()["unknown_reserved_microusd"] > 0
    finally:
        ledger.close()


@pytest.mark.parametrize("scope", [None, "invalid-scope"])
def test_ordinary_openai_conversation_gate_unchanged(monkeypatch, scope):
    from types import SimpleNamespace
    from uuid import uuid4

    from app.services import ai_orchestration

    monkeypatch.setattr(ai_orchestration, "get_settings", offline_settings)
    with pytest.raises(AIProviderError, match="configuration"):
        ai_orchestration.process_message(
            None, uuid4(), SimpleNamespace(name="openai"), None, evaluation_scope=scope
        )


def test_reasoning_usage_is_not_double_counted(tmp_path):
    ledger = Ledger(tmp_path / "usage.sqlite", Manifest())
    try:
        attempt = ledger.reserve("responses", payload(ledger.manifest))
        ledger.finish(
            attempt,
            {
                "usage": {
                    "input_tokens": 20,
                    "output_tokens": 10,
                    "input_tokens_details": {"cached_tokens": 5},
                    "output_tokens_details": {"reasoning_tokens": 7},
                }
            },
            0.1,
        )
        row = ledger.snapshot()["attempts"][0]
        assert row["reasoning_output_tokens"] == 7 and row["cached_input_tokens"] == 5
        assert row["cost_actual"] == ledger.manifest.cost("responses", 20, 10)
    finally:
        ledger.close()


@pytest.fixture(scope="module")
def database():
    if not os.environ.get("BRISTO_REAL_EVAL_ADMIN_DATABASE_URL"):
        pytest.skip("Run through tests/run_m45c.py for isolated PostgreSQL")
    environment = RealEnvironment()
    setup(environment)
    prepare(environment, approve=True)
    return environment


@pytest.fixture(scope="module")
def indexed(database, tmp_path_factory):
    ledger = Ledger(
        tmp_path_factory.mktemp("m45c") / "index.sqlite",
        Manifest(attempts=1000, tokens=10000000, spending_microusd=100000000),
    )
    try:
        session = MockSession(
            ledger,
            httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "data": [{"embedding": [1.0] + [0.0] * 1535}],
                        "usage": {"prompt_tokens": 1},
                    },
                )
            ),
        )
        result = index_prepared(database, ProfileEmbedding(session))
        assert result["variants"] == 15 and result["chunks"] == 61
        assert result["embedding_profiles"] == [session.profile]
        return database
    finally:
        ledger.close()


def test_preparation_idempotent_and_never_attaches_fake_real_vectors(database):
    before = inspect(database)
    assert before["chunks"] == 0
    assert prepare(database, approve=True) == before


def test_interrupted_indexing_preserves_approval_and_budget(database, tmp_path):
    ledger = Ledger(tmp_path / "interrupted.sqlite", Manifest())
    try:
        session = MockSession(
            ledger, httpx.MockTransport(lambda request: httpx.Response(503))
        )
        with pytest.raises(AIProviderError):
            index_prepared(database, ProfileEmbedding(session))
        assert ledger.snapshot()["stop_reason"] == "unknown_usage"
        assert inspect(database)["chunks"] == 0
    finally:
        ledger.close()


def test_index_lifecycle_and_schema_consistency(indexed, tmp_path):
    assert setup(indexed, check_only=True)["schema_drift"] is False
    ledger = Ledger(tmp_path / "x.sqlite", Manifest())
    try:
        session = MockSession(
            ledger,
            httpx.MockTransport(
                lambda request: pytest.fail("Repeated index must not call HTTP")
            ),
        )
        assert index_prepared(indexed, ProfileEmbedding(session))["chunks"] == 61
        assert ledger.snapshot()["attempts"] == []
    finally:
        ledger.close()


def test_raw_runner_continuity_grounding_reporting_and_unsent(
    indexed, tmp_path, monkeypatch
):
    from app.evaluation import real_runner
    from app.models.domain import AIProcessing

    original_process = real_runner.process_message
    hooks = []

    def admitted(db, source):
        assert (
            db.scalar(
                select(AIProcessing.id).where(
                    AIProcessing.source_message_id == source.id
                )
            )
            is None
        )
        hooks.append("claim")

    def finalized(db, source, claim_id):
        assert db.get(AIProcessing, claim_id) is not None
        hooks.append("finalize")

    def with_hooks(*args, **kwargs):
        return original_process(
            *args, **kwargs, before_claim=admitted, before_finalize=finalized
        )

    monkeypatch.setattr(real_runner, "process_message", with_hooks)
    calls = []
    transcript = {
        "Nonstick frying pan price": {
            "product_labels": ["Nonstick frying pan"],
            "requested_information": "price",
        },
        "24cm": {"action": "refine", "size_cm": 24, "requested_information": None},
        "Please answer in English": {
            "action": "follow_up",
            "requested_information": None,
        },
    }

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if request.url.path.endswith("embeddings"):
            return httpx.Response(
                200,
                json={
                    "data": [{"embedding": [1.0] + [0.0] * 1535}],
                    "usage": {"prompt_tokens": 1},
                },
            )
        data = json.loads(body["input"][0]["content"])
        if "sources" not in data:
            message = data["messages"][-1]["text"]
            assert "expected" not in data and "analysis_labels" not in data
            value = understanding(
                {
                    "delta": transcript[message],
                    "explicit_language": "en"
                    if message == "Please answer in English"
                    else None,
                },
                "en",
            ).model_dump()
        else:
            source = next(
                s
                for s in data["sources"]
                if any(f["predicate"] == "price" for f in s["facts"])
            )
            fact = next(f for f in source["facts"] if f["predicate"] == "price")
            value = {
                "outcome": "answer",
                "language": "en",
                "answer_text": "",
                "citations": [],
                "claims": [
                    {
                        "document_id": source["document_id"],
                        "chunk_id": source["chunk_id"],
                        "fact": fact,
                    }
                ],
            }
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(value)}],
                    }
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    ledger = Ledger(tmp_path / "run.sqlite", Manifest(input_tokens=65536))
    runner = RealRunner(
        RealEnvironment(
            runtime_database_url=indexed.runtime_database_url, admin_database_url=None
        ),
        MockSession(ledger, httpx.MockTransport(handler)),
    )
    try:
        runner.start()
        assert (
            runner.turn("Nonstick frying pan price")["outcome"]
            == "clarification_required"
        )
        row = runner.turn("24cm")
        assert row["sku"] == "TEST-NF-24" and row["outcome"] == "answer"
        assert (
            render_fact(
                validate_fact(fact_references()["TEST-NF-24:product:price"]), "en"
            )
            in row["draft"]
            and row["eligible_for_review"]
            and row["delivery"] == "unsent"
        )
        goal = row["state"]["preferences"]["requested_information"]
        row = runner.turn("Please answer in English")
        assert row["state"]["preferences"]["requested_information"] == goal
        assert row["accepted_claims"] and row["retrieval"]
        assert hooks == ["claim", "finalize"] * 3
        runner.end()
        output = export(runner, tmp_path / "reports")
        payload = json.loads(output.read_text(encoding="utf-8"))
        csv_rows = list(
            csv.DictReader(output.with_suffix(".csv").open(encoding="utf-8"))
        )
        assert json.loads(csv_rows[0]["data"]) == payload["summary"]
        assert payload["naturalness"]["score"] is None
        assert payload["accounting"]["actual_paid_cost"] == 0
        assert "fictional-offline-transport-only" not in output.read_text()
        with Session(runner.runtime) as db:
            assert db.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 0
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.direction == "outbound")
                )
                == 0
            )
        assert runner.reset()["status"] == "open"
    finally:
        runner.end(interrupted=True)
        runner.close()
        ledger.close()


def test_capacity_discloses_incomplete_work():
    capacity = Manifest(attempts=300, tokens=2700000).capacity()
    assert capacity["worst_case"]["attempts"] == 331
    assert capacity["all_work_fits"] is False
    assert Manifest().capacity()["all_work_fits"] is True


@pytest.mark.parametrize("value", ["=cmd", "+SUM()", " @formula", "-1"])
def test_csv_formula_cells_are_escaped(value):
    assert csv_safe(value).startswith("'")


@pytest.mark.parametrize("boundary", ["before", "between", "during"])
def test_planned_work_deadline_accounting(tmp_path, boundary):
    now = [0.0]
    ledger = Ledger(
        tmp_path / "deadline.sqlite",
        Manifest(seconds=60, turn_seconds=30),
        clock=lambda: now[0],
        wall=lambda: 0,
    )
    runner = object.__new__(RealRunner)
    runner.session = type("SessionStub", (), {"ledger": ledger})()
    runner.active, runner.planned, runner.rows, runner.conversations = None, [], [], []

    def start(**kwargs):
        ledger.begin_turn()
        runner.active = {
            "id": str(len(runner.conversations)),
            "turns": 0,
            "status": "open",
        }
        runner.conversations.append(runner.active)

    def turn(message, *, expected=None):
        assert isinstance(message, str) and expected is not None
        runner.active["turns"] += 1
        if boundary == "during":
            now[0] = 60

    def end(*, interrupted=False):
        for plan in runner.planned:
            if plan.get("conversation_id") == runner.active["id"]:
                plan.update(
                    status="incomplete" if interrupted else "complete",
                    turns=runner.active["turns"],
                )
        runner.active = None
        if boundary == "between":
            now[0] = 60

    runner.start, runner.turn, runner.end = start, turn, end
    script = [
        {
            "id": "one",
            "turns": [
                {
                    "message": "FICTIONAL one",
                    "delta": {},
                    "expected": {"outcome": "answer"},
                }
            ],
            "language": "en",
        },
        {
            "id": "two",
            "turns": [
                {
                    "message": "FICTIONAL two",
                    "delta": {},
                    "expected": {"outcome": "answer"},
                }
            ],
            "language": "en",
        },
    ]
    if boundary == "before":
        now[0] = 60
    try:
        runner.scripted(script)
        states = [p["status"] for p in runner.planned]
        assert (
            states
            == {
                "before": ["unstarted", "unstarted"],
                "between": ["complete", "unstarted"],
                "during": ["incomplete", "unstarted"],
            }[boundary]
        )
    finally:
        ledger.close()


def test_all_baseline_journeys_use_raw_http_and_keep_gold_outside_request(
    indexed, tmp_path
):
    script = journeys()
    expected_by_message = {
        turn["message"]: understanding(turn, journey["language"]).model_dump()
        for journey in script
        for turn in journey["turns"]
    }
    received = []

    def handler(request):
        body = json.loads(request.content)
        if request.url.path.endswith("embeddings"):
            return httpx.Response(
                200,
                json={
                    "data": [{"embedding": [1.0] + [0.0] * 1535}],
                    "usage": {"prompt_tokens": 1},
                },
            )
        data = json.loads(body["input"][0]["content"])
        assert (
            "expected" not in data
            and "delta" not in data
            and "analysis_labels" not in data
        )
        if "sources" in data:
            value = (
                FactProvider()
                .compose(
                    [],
                    data["response_language"],
                    [Source(**s) for s in data["sources"]],
                    discovery=data["discovery_state"],
                )
                .value.model_dump()
            )
        else:
            message = data["messages"][-1]["text"]
            received.append(message)
            value = expected_by_message[message]
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(value)}],
                    }
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    ledger = Ledger(tmp_path / "script.sqlite", Manifest(input_tokens=65536))
    runner = RealRunner(
        RealEnvironment(
            runtime_database_url=indexed.runtime_database_url, admin_database_url=None
        ),
        MockSession(ledger, httpx.MockTransport(handler)),
    )
    try:
        runner.scripted()
        assert len(runner.planned) == 19 and len(runner.rows) == 45
        assert received == [
            turn["message"] for journey in script for turn in journey["turns"]
        ]
        assert all(
            row["status"] == "completed"
            and row["requires_review"]
            and row["delivery"] == "unsent"
            for row in runner.rows
        )
        summary = report(runner)["summary"]
        assert (
            summary["completed"] == 19
            and summary["unstarted"] == summary["incomplete"] == 0
        )
        assert all(
            r["checks"].get("state_transaction_consistency") for r in runner.rows
        )
        path = export(runner, tmp_path / "script-report")
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert sum(s["turns"] for s in payload["language_slices"].values()) == 45
        for language in ("si", "ta", "si-Latn"):
            form = json.loads(
                (path.parent / ("native-review-" + language + ".json")).read_text(
                    encoding="utf-8"
                )
            )
            assert form["status"] == "pending" and form["items"]
            assert all(item["scores"] == {} for item in form["items"])
    finally:
        runner.end(interrupted=True)
        runner.close()
        ledger.close()


def test_example_replay_cli_and_capacity_are_offline(tmp_path):
    from app.evaluation.real_cli import replay_transport, write_example

    example = write_example(tmp_path)
    ledger = Ledger(tmp_path / "example.sqlite", Manifest(input_tokens=65536))
    try:
        session = MockSession(ledger, replay_transport(example))
        from app.evaluation.real_provider import RecordingProvider
        from app.integrations.ai import ContextMessage

        result = RecordingProvider(session).analyze(
            [ContextMessage("user", "24cm")],
            None,
            discovery={"requested_information": "price"},
            catalogue=[],
        )
        assert result.value.discovery.requested_information is None
        assert len(ledger.snapshot()["attempts"]) == 1
    finally:
        ledger.close()


def test_retirement_preserves_catalogue_and_history(indexed):
    from app.evaluation.knowledge import bundle_digest
    from app.evaluation.real_dataset import retire
    from app.models.domain import (
        KnowledgePublication,
        KnowledgeRevision,
        ProductVariant,
    )

    owner = engine_for(indexed, admin=True)
    try:
        with Session(owner) as db:
            before = {
                r.id: (r.manifest, r.approved_at, r.approved_by)
                for r in db.scalars(select(KnowledgeRevision))
            }
        retire(indexed, "bristo_m45c_eval:" + bundle_digest())
        with Session(owner) as db:
            assert db.scalar(select(func.count()).select_from(ProductVariant)) == 15
            assert (
                db.scalar(select(func.count()).select_from(KnowledgePublication)) == 0
            )
            assert {
                r.id: (r.manifest, r.approved_at, r.approved_by)
                for r in db.scalars(select(KnowledgeRevision))
            } == before
        with pytest.raises(ValueError):
            prepare(indexed, approve=True)
    finally:
        owner.dispose()
