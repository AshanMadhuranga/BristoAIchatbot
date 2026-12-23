"""Permanent acceptance regressions for conservative rules and planned work."""

import csv
import json
from types import SimpleNamespace

import pytest

from app.evaluation.benchmarks import journeys
from app.evaluation.simulator import Simulator
from app.evaluation.simulator_limits import Limits, Meter
from app.evaluation.simulator_provider import interpret
from app.evaluation.simulator_reporting import export, report


@pytest.mark.parametrize(
    "message",
    [
        "TEST-NF-24 28cm price",
        "TEST-NF-24 ceramic coating warranty",
        "TEST-NF-24 Ceramic frying pan warranty",
        "24cm or 28cm warranty",
        "TEST-NF-24 and TEST-CF-26 warranty",
        "Nonstick frying pan and Hopper pan warranty",
        "nonstick ceramic coating price",
        "TEST-NF-24 oven temperature specifications",
        "TEST-NF-24 weight specifications",
        "TEST-NF-24 price and warranty",
        "TEST-NF-24 specifications and warranty",
        "TEST-NF-24 price excluding tax",
        "TEST-NF-24 warranty for five years",
        "TEST-NF-24 not ceramic price",
        "do not remove induction",
        "remove induction but add dishwasher",
        "remove induction and I need dishwasher",
        "TEST-NF-24 dishwasher except induction",
    ],
)
def test_partial_or_contradictory_manual_input_abstains(message):
    analysis = interpret(message)
    assert analysis.confidence < 0.7 and analysis.language == "unknown"
    assert analysis.discovery.constraints is None
    assert analysis.discovery.sku is None
    assert analysis.discovery.size_cm is None


@pytest.mark.parametrize(
    "message",
    [
        "I do not want induction",
        "I don't want induction",
        "I do not need induction",
        "I don't need induction",
        "no longer induction",
        "without induction",
        "remove induction",
    ],
)
def test_explicit_requirement_negation_removes_instead_of_adds(message):
    analysis = interpret(message)
    assert analysis.confidence == 0.95
    assert analysis.discovery.constraints_action == "remove"
    assert analysis.discovery.constraints == ["induction_required"]
    assert analysis.discovery.requested_predicates is None


@pytest.mark.parametrize(
    "message,sku,size,coating",
    [
        ("TEST-NF-24 24cm warranty", "TEST-NF-24", 24.0, None),
        ("TEST-CF-26 ceramic coating", "TEST-CF-26", None, "Ceramic"),
        ("28cm price", None, 28.0, None),
        ("Nonstick frying pan 24cm warranty", None, 24.0, None),
    ],
)
def test_consistent_identity_and_correction_are_preserved(message, sku, size, coating):
    analysis = interpret(message)
    assert analysis.confidence == 0.95
    assert analysis.discovery.sku == sku
    assert analysis.discovery.size_cm == size
    assert analysis.discovery.coating == coating


def test_supported_specifications_keep_all_requested_predicates():
    delta = interpret("TEST-NF-24 size and coating specifications").discovery
    assert delta.requested_predicates == ["size_cm", "coating"]
    assert interpret("TEST-NF-24 specifications").confidence == 0.95
    assert interpret("compare TEST-NF-24 and TEST-CF-26").discovery.product_labels == [
        "TEST-NF-24",
        "TEST-CF-26",
    ]


def test_unknown_details_do_not_commit_an_explicit_language_preference():
    analysis = interpret("TEST-NF-24 oven temperature", explicit_language="ta")
    assert analysis.confidence == 0.0
    assert (
        analysis.explicit_language == "ta"
    )  # fallback may render in requested language
    assert analysis.discovery.sku is None  # no state proposal is authorized


class PlannedHarness(Simulator):
    """Real scripted planner/reporter; fake clock and DB-free lifecycle boundary."""

    def __init__(self, boundary):
        self.now = 0.0
        self.meter = Meter(Limits(seconds=10, turn_seconds=10), clock=lambda: self.now)
        self.active = None
        self.conversations = []
        self.rows = []
        self.planned_journeys = []
        self.boundary = boundary
        if boundary == "before":
            self.now = 11.0

    def start(self, *, journey=None, expected_turns=None):
        self.meter.turn_started = self.now
        self.meter.check()
        self.active = {
            "id": journey,
            "journey": journey,
            "mode": "scripted",
            "expected_turns": expected_turns,
            "turns": 0,
            "status": "open",
        }
        self.conversations.append(self.active)

    def turn(self, *args, **kwargs):
        self.meter.check()
        self.active["turns"] += 1
        if self.boundary == "during":
            self.now = 11.0
            self.meter.check()

    def end(self, *, interrupted=False):
        self.active["status"] = "incomplete" if interrupted else "complete"
        for planned in self.planned_journeys:
            if planned["conversation_id"] == self.active["id"]:
                planned.update(status=self.active["status"], turns=self.active["turns"])
        self.active = None
        if self.boundary == "between":
            self.now = 11.0


@pytest.mark.parametrize(
    "boundary,complete,incomplete,unstarted",
    [
        ("before", 0, 0, 19),
        ("between", 1, 0, 18),
        ("during", 0, 1, 18),
        ("none", 19, 0, 0),
    ],
)
def test_registered_work_survives_deadline_boundaries_and_all_exports(
    tmp_path, boundary, complete, incomplete, unstarted
):
    simulator = PlannedHarness(boundary)
    simulator.scripted()
    payload = report(simulator)
    summary = payload["summary"]
    assert len(payload["planned_journeys"]) == 19
    assert sum(p["expected_turns"] for p in payload["planned_journeys"]) == 45
    assert summary["planned_scripted_journeys"] == 19
    assert summary["completed_scripted_journeys"] == complete
    assert summary["incomplete_scripted_journeys"] == incomplete
    assert summary["unstarted_scripted_journeys"] == unstarted
    assert complete + incomplete + unstarted == 19
    assert simulator.meter.snapshot()["stop_reason"] == (
        None if boundary == "none" else "run_deadline"
    )
    assert summary["stop_reason"] == simulator.meter.snapshot()["stop_reason"]
    assert summary["stopped"] == simulator.meter.stopped
    assert sum(simulator.meter.calls.values()) == 0
    json_path, csv_path = export(simulator, tmp_path)
    assert json.loads(json_path.read_text(encoding="utf-8"))["summary"] == summary
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8-sig", newline="")))
    assert rows[0]["record_type"] == "summary"
    assert json.loads(rows[0]["summary"]) == summary
    assert json.loads(rows[0]["planned_journeys"]) == payload["planned_journeys"]
    with pytest.raises(ValueError, match="already registered"):
        simulator.scripted()


@pytest.mark.parametrize(
    "limits,reason",
    [
        (Limits(requests=1), "request_limit"),
        (Limits(tokens=1), "token_limit"),
        (Limits(spending_microusd=0), "simulated_spending_limit"),
    ],
)
def test_stop_reason_is_stable(limits, reason):
    from app.evaluation.simulator_limits import LimitReached

    meter = Meter(limits)
    if reason == "request_limit":
        meter.call("embedding", "fixture", lambda: None)
    with pytest.raises(LimitReached):
        meter.call("analysis", "fixture", lambda: None)
    assert meter.snapshot()["stop_reason"] == reason
    with pytest.raises(LimitReached):
        meter.check()
    assert meter.snapshot()["stop_reason"] == reason


def test_manual_report_does_not_invent_a_scripted_plan():
    simulator = SimpleNamespace(
        rows=[], conversations=[], meter=Meter(), planned_journeys=[]
    )
    assert report(simulator)["summary"]["planned_scripted_journeys"] == 0
    assert len(journeys()) == 19
