"""Paid-activation infrastructure, tested only with fictional authorization/mock HTTP."""

import json
import os
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import text

from app.evaluation.benchmarks import understanding
from app.evaluation.knowledge import bundle_digest
from app.evaluation.live_cli import LiveRunner, proposal, selected_journeys
from app.evaluation.live_controls import (
    Authorization,
    LiveLedger,
    LiveManifest,
    StageLimit,
)
from app.evaluation.live_transport import LiveSession, PhysicalTransport
from app.evaluation.real_config import RealEnvironment
from app.evaluation.real_dataset import index_prepared, prepare
from app.evaluation.real_environment import engine_for, setup
from app.evaluation.real_ledger import EvaluationStopped
from app.evaluation.real_provider import ProfileEmbedding, RecordingProvider
from app.evaluation.real_reporting import report
from app.evaluation.simulator_provider import FactProvider
from app.integrations.ai import AIProviderError, ContextMessage, Source


def manifest(**kwargs):
    return LiveManifest(
        model="fixture-model",
        embedding_model="fixture-embedding",
        execution="mock-http-test",
        tokenizer_model="fixture-byte-BPE",
        tokenizer_reviewed=True,
        pricing_version="fixture-rates",
        pricing_reviewed=True,
        schema_reviewed=True,
        paid_approved=True,
        input_microusd_per_million=1000000,
        input_reservation_microusd_per_million=2500000,
        cached_input_microusd_per_million=50000,
        output_microusd_per_million=5000000,
        embedding_microusd_per_million=20000,
        **kwargs,
    )


def authorization(path, profile, stage="compatibility", **kwargs):
    now = datetime.now(UTC)
    return Authorization(
        authorization_id="fictional-approval",
        approved=True,
        approved_by="FICTIONAL TEST reviewer",
        project_id="proj_fictional",
        manifest_digest=profile.digest,
        dataset_digest=bundle_digest(),
        ledger_path=str(path.resolve()),
        not_before=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),
        stages={
            stage: StageLimit(
                attempts=profile.attempts,
                tokens=profile.tokens,
                spending_microusd=profile.admitted_spend,
                seconds=profile.seconds,
            )
        },
        **kwargs,
    )


def ledger(tmp_path, stage="compatibility", **kwargs):
    profile = manifest(**kwargs)
    path = tmp_path / "cumulative.sqlite"
    return LiveLedger(
        path, profile, authorization(path, profile, stage), stage, enabled=True
    )


def response(model, value=None, **usage):
    return httpx.Response(
        200,
        json={
            "model": model,
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(value)}],
                }
            ],
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "input_tokens_details": {"cached_tokens": 2},
                "output_tokens_details": {"reasoning_tokens": 3},
                **usage,
            },
        },
    )


@pytest.mark.parametrize(
    "defect",
    [
        "disabled",
        "unapproved",
        "manifest",
        "dataset",
        "ledger",
        "expired",
        "future",
        "stage",
        "tokenizer",
        "pricing",
        "schema",
        "paid",
    ],
)
def test_authorization_gates_reject_before_dispatch(tmp_path, defect):
    profile = manifest()
    path = tmp_path / "x.sqlite"
    receipt = authorization(path, profile)
    enabled = True
    if defect == "disabled":
        enabled = False
    elif defect == "unapproved":
        receipt = receipt.model_copy(update={"approved": False})
    elif defect in {"manifest", "dataset"}:
        receipt = receipt.model_copy(update={defect + "_digest": "0" * 64})
    elif defect == "ledger":
        path = tmp_path / "fresh-budget.sqlite"
    elif defect == "expired":
        receipt = receipt.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    elif defect == "future":
        receipt = receipt.model_copy(
            update={"not_before": datetime.now(UTC) + timedelta(hours=1)}
        )
    elif defect == "stage":
        receipt = receipt.model_copy(
            update={"stages": {"index": next(iter(receipt.stages.values()))}}
        )
    elif defect in {"tokenizer", "pricing", "schema"}:
        profile = profile.model_copy(update={defect + "_reviewed": False})
    else:
        profile = profile.model_copy(update={"paid_approved": False})
    with pytest.raises(ValueError):
        LiveLedger(path, profile, receipt, "compatibility", enabled=enabled)
    assert not path.exists()


@pytest.mark.parametrize(
    "defect", ["target", "relative", "timezone", "dimensions", "rate", "retry"]
)
def test_invalid_receipts_profiles(tmp_path, defect):
    profile = manifest()
    raw = authorization(tmp_path / "x", profile).model_dump()
    with pytest.raises(ValidationError):
        if defect == "target":
            Authorization(**{**raw, "target": "127.0.0.1:5545/bristo_m45_eval"})
        elif defect == "relative":
            Authorization(**{**raw, "ledger_path": "relative.sqlite"})
        elif defect == "timezone":
            Authorization(**{**raw, "not_before": datetime.now()})
        else:
            values = (
                {"dimensions": 3072}
                if defect == "dimensions"
                else {"input_reservation_microusd_per_million": 1}
                if defect == "rate"
                else {"retries": 1}
            )
            LiveManifest(**{**profile.model_dump(), **values})


def test_stage_and_cumulative_limits_persist(tmp_path):
    profile = manifest(attempts=4)
    path = tmp_path / "x.sqlite"
    receipt = authorization(path, profile)
    receipt = receipt.model_copy(
        update={
            "stages": {
                "compatibility": StageLimit(
                    attempts=1, tokens=100000, spending_microusd=100000, seconds=100
                )
            }
        }
    )
    book = LiveLedger(path, profile, receipt, "compatibility", enabled=True)
    payload = {"model": profile.model, "max_output_tokens": profile.output_tokens}
    try:
        attempt = book.reserve("responses", payload)
        book.finish(attempt, {"usage": {"input_tokens": 10, "output_tokens": 5}}, 0.01)
        with pytest.raises(EvaluationStopped):
            book.reserve("responses", payload)
        assert len(book.snapshot()["attempts"]) == 1
    finally:
        book.close()
    resumed = LiveLedger(path, profile, receipt, "compatibility", enabled=True)
    try:
        with pytest.raises(EvaluationStopped):
            resumed.reserve("responses", payload)
    finally:
        resumed.close()


@pytest.mark.parametrize("kind", ["tokens", "spend", "deadline", "mutated-receipt"])
def test_stage_specific_boundaries(tmp_path, kind):
    book = ledger(tmp_path)
    payload = {
        "model": book.manifest.model,
        "max_output_tokens": book.manifest.output_tokens,
    }
    try:
        attempt = book.reserve("responses", payload)
        book.finish(attempt, {"usage": {"input_tokens": 10, "output_tokens": 5}}, 0.01)
        limit = book.authorization.stages["compatibility"]
        if kind == "tokens":
            book.db.execute("UPDATE attempts SET input_actual=?", (limit.tokens,))
        elif kind == "spend":
            book.db.execute(
                "UPDATE attempts SET cost_actual=?", (limit.spending_microusd,)
            )
        elif kind == "deadline":
            book.db.execute(
                "UPDATE stage_clocks SET started=?", (book.wall() - limit.seconds - 1,)
            )
        else:
            book.authorization.stages.clear()
        with pytest.raises(EvaluationStopped):
            book.reserve("responses", payload)
        assert len(book.snapshot()["attempts"]) == 1
    finally:
        book.close()


def test_unapproved_physical_transport_cannot_dispatch(tmp_path):
    book = ledger(tmp_path)
    try:
        from app.evaluation.real_provider import MockSession

        with pytest.raises(ValueError):
            MockSession(
                book,
                httpx.MockTransport(
                    lambda request: pytest.fail(
                        "A live manifest cannot label synthetic output as real"
                    )
                ),
            )
        with pytest.raises(ValueError):
            PhysicalTransport(SecretStr("FICTIONAL"), book, None)
        with pytest.raises(ValueError):
            LiveSession(
                book,
                None,
                enabled=False,
                test_transport=httpx.MockTransport(
                    lambda request: pytest.fail("Disabled gate must not dispatch")
                ),
            )
        assert book.snapshot()["attempts"] == []
    finally:
        book.close()


@pytest.mark.parametrize("bound", ["authorization", "stage", "request", "turn", "run"])
def test_near_expiry_remaining_clips_every_deadline(tmp_path, bound):
    profile = manifest(seconds=7200 if bound == "authorization" else 2700)
    path = tmp_path / "near-expiry.sqlite"
    receipt = authorization(path, profile)
    clocks = {"monotonic": 100.0, "wall": time.time()}
    book = LiveLedger(
        path,
        profile,
        receipt,
        "compatibility",
        enabled=True,
        clock=lambda: clocks["monotonic"],
        wall=lambda: clocks["wall"],
    )
    payload = {"model": profile.model, "max_output_tokens": profile.output_tokens}
    try:
        if bound == "authorization":
            clocks["wall"] = receipt.expires_at.timestamp() - 0.25
        elif bound == "stage":
            started = book.db.execute("SELECT started FROM stage_clocks").fetchone()[0]
            clocks["wall"] = started + receipt.stages["compatibility"].seconds - 0.25
        elif bound == "turn":
            clocks["monotonic"] += profile.turn_seconds - 0.25
        elif bound == "run":
            clocks["monotonic"] += profile.seconds - 0.25
            book.begin_turn()
        book.reserve("responses", payload)
        if bound == "request":
            clocks["monotonic"] += profile.request_seconds - 0.25
        assert book.remaining() == pytest.approx(0.25, abs=0.001)
    finally:
        book.close()


def test_near_expiry_delayed_arm_refuses_dispatch(database, tmp_path, monkeypatch):
    from app.evaluation import live_transport

    profile = manifest(request_seconds=1).model_copy(update={"execution": "live"})
    path = tmp_path / "delayed-arm.sqlite"
    clocks = {"monotonic": 100.0, "wall": time.time()}
    book = LiveLedger(
        path,
        profile,
        authorization(path, profile),
        "compatibility",
        enabled=True,
        clock=lambda: clocks["monotonic"],
        wall=lambda: clocks["wall"],
    )
    original_marker = live_transport.marker

    def delayed_marker(*args, **kwargs):
        value = original_marker(*args, **kwargs)
        clocks["monotonic"] += 2
        clocks["wall"] += 2
        return value

    monkeypatch.setattr(live_transport, "marker", delayed_marker)
    transport = PhysicalTransport(SecretStr("FICTIONAL NO API KEY"), book, database)
    payload = {
        "model": profile.model,
        "max_output_tokens": profile.output_tokens,
        "store": False,
        "text": {"format": {"strict": True}},
    }
    try:
        attempt = book.reserve("responses", payload)
        with pytest.raises(EvaluationStopped):
            transport.arm(1, attempt, "responses", payload)
        assert transport.process is None
        assert (
            book.db.execute("SELECT count(*) FROM physical_dispatches").fetchone()[0]
            == 0
        )
        book.unknown(attempt)
        assert book.snapshot()["unknown_reserved_microusd"] > 0
    finally:
        transport.cancel()
        book.close()


@pytest.mark.parametrize(
    "defect", ["model", "usage", "details", "cache", "reasoning", "timeout", "status"]
)
def test_live_reconciliation_unknown_and_no_retry(tmp_path, monkeypatch, defect):
    book = ledger(tmp_path, request_seconds=0.05, turn_seconds=1)
    calls = []

    def handler(request):
        calls.append(1)
        if defect == "timeout":
            time.sleep(0.15)
        if defect == "status":
            return httpx.Response(429)
        data = json.loads(
            response(
                "other" if defect == "model" else book.manifest.model,
                understanding({"delta": {}}, "en").model_dump(),
            ).content
        )
        if defect == "usage":
            data.pop("usage")
        elif defect == "details":
            data["usage"].pop("input_tokens_details")
        elif defect == "cache":
            data["usage"]["input_tokens_details"]["cached_tokens"] = 100
        elif defect == "reasoning":
            data["usage"]["output_tokens_details"]["reasoning_tokens"] = 100
        return httpx.Response(200, json=data)

    try:
        session = LiveSession(
            book, None, enabled=True, test_transport=httpx.MockTransport(handler)
        )
        monkeypatch.setattr(session, "authorize_context", lambda: None)
        with pytest.raises(AIProviderError):
            RecordingProvider(session).analyze(
                [ContextMessage("user", "FICTIONAL")],
                None,
                discovery=None,
                catalogue=[],
            )
        assert len(calls) == len(book.snapshot()["attempts"]) == 1
        assert book.snapshot()["unknown_reserved_microusd"] > 0
    finally:
        book.close()


def test_cached_reasoning_accounting_and_profile_separation(tmp_path, monkeypatch):
    book = ledger(tmp_path)
    try:
        session = LiveSession(
            book,
            None,
            enabled=True,
            test_transport=httpx.MockTransport(
                lambda request: response(
                    book.manifest.model,
                    understanding(
                        {"delta": {"requested_information": None}}, "en"
                    ).model_dump(),
                )
            ),
        )
        monkeypatch.setattr(session, "authorize_context", lambda: None)
        RecordingProvider(session).analyze(
            [ContextMessage("user", "FICTIONAL 24cm")],
            None,
            discovery=None,
            catalogue=[],
        )
        snap = book.snapshot()
        row = snap["attempts"][0]
        assert row["cost_actual"] == book.manifest.reconciled_cost(
            "responses", 10, 5, 2
        )
        assert row["cost_actual"] < row["cost_reserved"]
        assert row["reasoning_output_tokens"] == 3
        assert (
            snap["actual_paid_cost"] == 0
            and snap["mode"] == "controlled_live_mock_http"
        )
        assert session.profile.startswith("live-test-http:")
        assert book.manifest.model_copy(
            update={"execution": "live"}
        ).embedding_profile.startswith("openai-live:")
        assert (
            book.manifest.model_copy(update={"execution": "live"}).embedding_profile
            != session.profile
        )
    finally:
        book.close()


def test_receipt_not_replaceable_after_crash(tmp_path):
    book = ledger(tmp_path)
    profile, receipt = book.manifest, book.authorization
    book.reserve(
        "responses",
        {"model": profile.model, "max_output_tokens": profile.output_tokens},
    )
    book.close()
    resumed = LiveLedger(
        tmp_path / "cumulative.sqlite", profile, receipt, "compatibility", enabled=True
    )
    try:
        assert resumed.snapshot()["unknown_reserved_microusd"] > 0
        with pytest.raises(EvaluationStopped):
            resumed.check()
    finally:
        resumed.close()
    with pytest.raises(ValueError):
        LiveLedger(
            tmp_path / "cumulative.sqlite",
            profile,
            receipt.model_copy(update={"approved_by": "different"}),
            "compatibility",
            enabled=True,
        )


def slow_physical_fixture(connection, path, payload, key, seconds, project_id):
    time.sleep(10)  # No networking; parent must terminate this isolated child.


def test_physical_cancellation_without_network(monkeypatch, tmp_path, database):
    from app.evaluation import live_transport

    monkeypatch.setattr(live_transport, "_physical", slow_physical_fixture)
    profile = manifest().model_copy(update={"execution": "live"})
    path = tmp_path / "physical.sqlite"
    book = LiveLedger(
        path, profile, authorization(path, profile), "compatibility", enabled=True
    )
    transport = PhysicalTransport(SecretStr("FICTIONAL NOT AN API KEY"), book, database)
    payload = {
        "model": profile.model,
        "store": False,
        "max_output_tokens": profile.output_tokens,
        "text": {"format": {"strict": True}},
    }
    attempt = book.reserve("responses", payload)
    transport.arm(0.05, attempt, "responses", payload)
    started = time.monotonic()
    with pytest.raises(httpx.ReadTimeout):
        transport.handle_request(
            httpx.Request("POST", "https://api.openai.com/v1/responses", json=payload)
        )
    assert time.monotonic() - started < 5
    assert transport.process is None
    with pytest.raises(sqlite3.IntegrityError):
        transport.arm(0.05, attempt, "responses", payload)
    book.unknown(attempt)
    book.close()


@pytest.mark.parametrize(
    "scope,turns", [("smoke", 8), ("pilot", 16), ("benchmark", 45)]
)
def test_stage_benchmark_texts_and_no_gold_injection(scope, turns):
    assert sum(len(j["turns"]) for j in selected_journeys(scope)) == turns


def test_proposals_never_authorize_or_require_key(tmp_path):
    result = proposal(tmp_path, "all")
    assert result["approved"] is False
    profile = LiveManifest.model_validate_json(
        (tmp_path / "manifest.proposed.json").read_text()
    )
    receipt = Authorization.model_validate_json(
        (tmp_path / "authorization.proposed.json").read_text()
    )
    assert not profile.paid_approved and not receipt.approved
    assert (
        sum(s.spending_microusd for s in receipt.stages.values())
        <= profile.admitted_spend
    )
    with pytest.raises(ValueError):
        LiveLedger(receipt.ledger_path, profile, receipt, "compatibility", enabled=True)


@pytest.fixture(scope="module")
def database():
    if os.environ.get("BRISTO_M45D_DISPOSABLE") != "generated-by-m45d-runner":
        pytest.skip("Use guarded 4.5D disposable runner")
    environment = RealEnvironment()
    nonce = os.environ.get("BRISTO_M45D_NONCE")
    owner = engine_for(environment, admin=True)
    try:
        with owner.connect() as connection:
            assert (
                nonce
                and connection.scalar(
                    text("SELECT current_setting('bristo.disposable_nonce',true)")
                )
                == nonce
            )
    finally:
        owner.dispose()
    setup(environment)
    prepare(environment, approve=True)
    yield environment
    # Only the generated 5547 instance; return a blank schema for the original
    # 4.5C module's own independent fixture. Never runs on persistent profiles.
    owner = engine_for(environment, admin=True)
    try:
        with owner.begin() as connection:
            assert (
                connection.scalar(text("SELECT current_database()"))
                == "bristo_m45c_eval"
            )
            assert (
                connection.scalar(
                    text("SELECT current_setting('bristo.disposable_nonce',true)")
                )
                == nonce
            )
            connection.exec_driver_sql("DROP SCHEMA public CASCADE")
            connection.exec_driver_sql("CREATE SCHEMA public")
    finally:
        owner.dispose()


def test_context_gate_before_any_http(database, tmp_path):
    book = ledger(tmp_path, stage="smoke")
    try:
        session = LiveSession(
            book,
            database,
            enabled=True,
            test_transport=httpx.MockTransport(
                lambda request: pytest.fail("Unindexed dataset must not dispatch HTTP")
            ),
        )
        with pytest.raises(ValueError):
            session.authorize_context()
        assert book.snapshot()["attempts"] == []
    finally:
        book.close()


def test_four_call_compatibility_uses_approved_facts_only(database, tmp_path):
    from app.evaluation.live_cli import compatibility

    book = ledger(tmp_path, attempts=4, tokens=60000, spending_microusd=250000)

    def handler(request):
        body = json.loads(request.content)
        if request.url.path.endswith("embeddings"):
            return httpx.Response(
                200,
                json={
                    "model": "fixture-embedding",
                    "data": [{"embedding": [1.0] + [0.0] * 1535}],
                    "usage": {"prompt_tokens": 1},
                },
            )
        data = json.loads(body["input"][0]["content"])
        value = (
            FactProvider()
            .compose(
                [],
                "en",
                [Source(**s) for s in data["sources"]],
                discovery=data["discovery_state"],
            )
            .value.model_dump()
            if "sources" in data
            else understanding(
                {"delta": {"sku": "TEST-NF-24", "requested_information": "price"}}, "en"
            ).model_dump()
        )
        return response("fixture-model", value)

    try:
        session = LiveSession(
            book, database, enabled=True, test_transport=httpx.MockTransport(handler)
        )
        result = compatibility(session)
        assert result["attempts"] == 4
        assert all(a["state"] == "complete" for a in book.snapshot()["attempts"])
        assert book.snapshot()["actual_paid_cost"] == 0
    finally:
        book.close()


def test_authorized_index_runner_and_no_synthetic_real_label(database, tmp_path):
    def handler(request):
        body = json.loads(request.content)
        if request.url.path.endswith("embeddings"):
            return httpx.Response(
                200,
                json={
                    "model": "fixture-embedding",
                    "data": [{"embedding": [1.0] + [0.0] * 1535}],
                    "usage": {"prompt_tokens": 1},
                },
            )
        data = json.loads(body["input"][0]["content"])
        assert "expected" not in data and "analysis_labels" not in data
        assert body["reasoning"] == {"effort": "none"}
        assert int(request.headers["content-length"]) == len(request.content)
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
            value = understanding(
                {
                    "delta": {"sku": "TEST-NF-24", "requested_information": "price"}
                    if "price" in message
                    else {"action": "follow_up", "requested_information": None},
                    "explicit_language": "en",
                },
                "en",
            ).model_dump()
        return response("fixture-model", value)

    path = tmp_path / "index.sqlite"
    profile = manifest(input_tokens=65536)
    receipt = authorization(path, profile, stage="index")
    book = LiveLedger(path, profile, receipt, "index", enabled=True)
    try:
        session = LiveSession(
            book, database, enabled=True, test_transport=httpx.MockTransport(handler)
        )
        result = index_prepared(database, ProfileEmbedding(session))
        assert result["embedding_profiles"] == [profile.embedding_profile]
        assert profile.embedding_profile.startswith("live-test-http:")
    finally:
        book.close()
    path = tmp_path / "chat.sqlite"
    book = LiveLedger(
        path, profile, authorization(path, profile, "smoke"), "smoke", enabled=True
    )
    runner = None
    try:
        environment = RealEnvironment(
            runtime_database_url=database.runtime_database_url, admin_database_url=None
        )
        session = LiveSession(
            book, environment, enabled=True, test_transport=httpx.MockTransport(handler)
        )
        runner = LiveRunner(environment, session)
        runner.start()
        row = runner.turn("FICTIONAL TEST-NF-24 price")
        assert (
            row["outcome"] == "answer"
            and row["eligible_for_review"]
            and row["requires_review"]
        )
        row = runner.turn("Please answer in English")
        assert (
            row["state"]["requested_information"] == "price"
            and row["delivery"] == "unsent"
        )
        result = report(runner)
        assert (
            result["mode"] == "controlled_live_mock_http"
            and not result["model_approved"]
        )
        assert result["accounting"]["actual_paid_cost"] == 0
        assert setup(database, check_only=True)["schema_drift"] is False
    finally:
        if runner:
            runner.end()
            runner.close()
        book.close()
