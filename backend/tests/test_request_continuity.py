"""Omitted incoming topics are not explicit requests for general information."""

import pytest
from pydantic import ValidationError

from app.evaluation.benchmarks import understanding
from app.evaluation.simulator_provider import interpret
from app.integrations.conversation import DiscoveryDelta
from app.services.conversation_discovery import resolve_request


@pytest.mark.parametrize("value", ["omitted", None, "general", "warranty"])
def test_incoming_topic_contract_distinguishes_omission(value):
    raw = understanding({"delta": {}}, "en").discovery.model_dump()
    if value == "omitted":
        raw.pop("requested_information")
    else:
        raw["requested_information"] = value
    parsed = DiscoveryDelta.model_validate(raw)
    assert parsed.requested_information == (None if value == "omitted" else value)
    # Keep the explicit nullable field required in strict structured-output JSON.
    assert "requested_information" in DiscoveryDelta.model_json_schema()["required"]


@pytest.mark.parametrize(
    "message",
    [
        "24cm",
        "TEST-CF-26",
        "Please answer in English",
        "I need induction",
        "remove induction",
        "clear requirements",
    ],
)
def test_manual_non_question_delta_omits_information_request(message):
    analysis = interpret(message)
    assert analysis.confidence == 0.95
    assert analysis.discovery.requested_information is None


@pytest.mark.parametrize(
    "message,topic",
    [
        ("warranty", "warranty"),
        ("price", "price"),
        ("general information", "general"),
        ("size and coating specifications", "specifications"),
    ],
)
def test_manual_explicit_topic_remains_explicit(message, topic):
    assert interpret(message).discovery.requested_information == topic


@pytest.mark.parametrize(
    "action,phase,expected",
    [
        ("follow_up", "active", "price"),
        ("refine", "active", "price"),
        ("switch", "active", "price"),
        ("new_topic", "active", "general"),
        ("greeting", "active", "general"),
        ("closing", "active", "general"),
        ("refine", "closed", "general"),
    ],
)
def test_shared_request_inheritance_and_reset_boundaries(action, phase, expected):
    delta = understanding(
        {"delta": {"action": action, "requested_information": None}}, "en"
    ).discovery
    assert resolve_request(
        delta,
        {
            "requested_information": "price",
            "requested_predicates": ["price"],
            "phase": phase,
        },
    ) == (expected, ["price"] if expected == "price" else None)


def test_broad_explicit_request_clears_previous_exact_predicates():
    delta = understanding(
        {"delta": {"requested_information": "general"}}, "en"
    ).discovery
    assert resolve_request(
        delta, {"requested_information": "price", "requested_predicates": ["price"]}
    ) == ("general", None)


def test_invalid_information_and_empty_predicates_still_rejected():
    raw = understanding({"delta": {}}, "en").discovery.model_dump()
    with pytest.raises(ValidationError):
        DiscoveryDelta.model_validate({**raw, "requested_information": "invented"})
    with pytest.raises(ValidationError):
        DiscoveryDelta.model_validate({**raw, "requested_predicates": []})
