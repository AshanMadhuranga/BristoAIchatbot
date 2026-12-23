"""Pure offline simulator limits, rules and sanitized report contracts."""

import json
from types import SimpleNamespace

import pytest

from app.evaluation.simulator_limits import LimitReached, Limits, Meter
from app.evaluation.simulator_provider import interpret
from app.evaluation.simulator_reporting import export, report
from app.integrations.ai import AIProviderError


@pytest.mark.parametrize(
    "language,message",
    [
        ("en", "TEST-NF-24 warranty"),
        ("si", "වගකීම"),
        ("ta", "விலை"),
        ("si-Latn", "mata price kiyada"),
        ("si-en", "වගකීම warranty"),
        ("ta-en", "விலை price"),
    ],
)
def test_manual_mock_language_modes(language, message):
    result = interpret(message)
    assert result.language == language
    assert result.confidence == 0.95


def test_manual_unknown_is_clarification_not_invented_semantics():
    result = interpret("fictional flibbertigibbet")
    assert result.confidence == 0 and result.language == "unknown"


@pytest.mark.parametrize(
    "message,operation,values",
    [
        ("I need induction", "add", ["induction_required"]),
        ("remove induction", "remove", ["induction_required"]),
        ("replace requirements dishwasher", "replace", ["dishwasher_required"]),
        ("clear requirements", "replace", []),
    ],
)
def test_manual_requirement_operations(message, operation, values):
    delta = interpret(message).discovery
    assert delta.constraints_action == operation and delta.constraints == values


def test_manual_comparison_and_refund_distinction():
    delta = interpret("compare TEST-NF-24 and TEST-CF-26").discovery
    assert delta.product_labels == ["TEST-NF-24", "TEST-CF-26"] and delta.sku is None
    assert interpret("refund policy").intent == "product_information"
    assert interpret("refund me").intent == "refund"


@pytest.mark.parametrize(
    "limits", [Limits(requests=1), Limits(tokens=1), Limits(spending_microusd=0)]
)
def test_limits_stop_before_excess_operation(limits):
    meter = Meter(limits)
    called = []
    if limits.requests == 1:
        meter.call("analysis", "fictional", lambda: called.append(1))
    count = len(called)
    with pytest.raises(LimitReached):
        meter.call("analysis", "fictional", lambda: called.append(1))
    assert len(called) == count and meter.stopped
    with pytest.raises(LimitReached):
        meter.call("analysis", "fictional", lambda: called.append(1))


def test_limits_accounting_is_explicitly_simulated():
    meter = Meter(Limits(microusd_per_token=2))
    assert meter.call("embedding", "abcd", lambda: 7) == 7
    view = meter.snapshot()
    assert view["actual_paid_cost"] == 0
    assert view["simulated_spend_microusd"] == view["estimated_reserved_tokens"] * 2
    assert view["calls"] == {"analysis": 0, "generation": 0, "embedding": 1}


@pytest.mark.parametrize("kind", ["run", "turn", "operation"])
def test_deadlines_are_checked_before_and_after_calls(kind):
    now = [0.0]
    meter = Meter(Limits(seconds=10, turn_seconds=5), clock=lambda: now[0])

    def operation():
        now[0] = 6

    if kind == "run":
        now[0] = 11
        meter.turn_started = 11
    elif kind == "turn":
        now[0] = 6
    with pytest.raises(LimitReached):
        meter.call("analysis", "fixture", operation)
    assert meter.calls["analysis"] == (1 if kind == "operation" else 0)


def test_retry_cap_charges_each_attempt_and_does_not_retry_nonretryable():
    meter = Meter(Limits(retries=1))

    def timeout():
        raise AIProviderError("timeout", retryable=True)

    with pytest.raises(AIProviderError, match="timeout"):
        meter.call("analysis", "fixture", timeout)
    assert meter.calls["analysis"] == 2 and meter.retries == 1

    def rejected():
        raise AIProviderError("request_rejected")

    with pytest.raises(AIProviderError, match="request_rejected"):
        meter.call("analysis", "fixture", rejected)
    assert meter.calls["analysis"] == 3 and meter.retries == 1


def test_reports_omit_free_text_and_account_for_missing_work(tmp_path):
    row = {
        "message": "PRIVATE SENTINEL",
        "draft": "PRIVATE SENTINEL",
        "state": {"preferences": {"product": {"value": "PRIVATE SENTINEL"}}},
        "evidence": [{"quote": "PRIVATE SENTINEL", "title": "PRIVATE SENTINEL"}],
        "checks": {"outcome": False},
        "expected": {"outcome": "answer"},
        "handoff": True,
        "duration_seconds": 0.5,
        "status": "failed",
        "error_code": "timeout",
    }
    sim = SimpleNamespace(
        rows=[row],
        meter=Meter(),
        conversations=[{"mode": "scripted", "status": "incomplete"}],
    )
    payload = report(sim)
    assert payload["summary"]["unnecessary_handoffs"] == 1
    assert payload["summary"]["failed_turns"] == 1
    assert payload["summary"]["incomplete_conversations"] == 1
    assert payload["summary"]["unstarted_scripted_journeys"] == 18
    paths = export(sim, tmp_path)
    assert "PRIVATE SENTINEL" not in json.dumps(payload)
    assert all(
        "PRIVATE SENTINEL" not in p.read_text(encoding="utf-8-sig") for p in paths
    )
    assert export(sim, tmp_path) != paths


def test_manual_report_has_no_unmeasured_accuracy():
    sim = SimpleNamespace(rows=[], meter=Meter(), conversations=[])
    payload = report(sim)
    assert (
        payload["metrics"] == {} and payload["summary"]["mean_latency_seconds"] is None
    )
    assert payload["evaluation"] == "offline_mock_contracts_not_real_ai_accuracy"


@pytest.mark.parametrize(
    "flag,value",
    [
        ("ai_openai_enabled", True),
        ("whatsapp_outbound_enabled", True),
        ("ai_scheduling_enabled", True),
        ("ai_provider", "openai"),
    ],
)
def test_simulator_refuses_external_capabilities_before_database_access(
    monkeypatch, flag, value
):
    from app.core.config import get_settings
    from app.evaluation.simulator import Simulator

    monkeypatch.setattr(get_settings(), flag, value)
    with pytest.raises(ValueError, match="offline mock-only"):
        Simulator(None)
