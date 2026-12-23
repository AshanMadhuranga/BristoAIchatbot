"""Allowlisted exports exclude customer messages, drafts, quotes and credentials."""

import csv
import json
from pathlib import Path
from statistics import mean
from uuid import uuid4

from app.evaluation.knowledge import VERSION, bundle_digest


def sanitized(row):
    keys = (
        "conversation_id",
        "journey",
        "mode",
        "turn",
        "detected_language",
        "analysis_completed",
        "requested_language",
        "response_language",
        "intent",
        "sku",
        "variant_id",
        "outcome",
        "clarification",
        "handoff",
        "requires_review",
        "eligible_for_review",
        "delivery",
        "status",
        "error_code",
        "duration_seconds",
        "provider_calls",
        "accounting",
        "checks",
        "state_continuity",
    )
    result = {k: row.get(k) for k in keys}
    result["evidence"] = [
        {k: c.get(k) for k in ("document_id", "chunk_id", "revision_id", "fact_id")}
        for c in row.get("evidence", [])
    ]
    expected = row.get("expected")
    result["expected"] = (
        {
            k: expected[k]
            for k in ("outcome", "sku", "language", "comparison", "requirements")
            if k in expected
        }
        if expected is not None
        else None
    )
    state = row.get("state", {})
    result["state"] = {
        k: state.get(k)
        for k in (
            "response_language",
            "selected_variant_id",
            "comparison_variants",
            "candidate_variants",
            "pending_clarification",
            "state_version",
        )
    }
    # Only closed-vocabulary requirements; free-form preference values stay local.
    result["state"]["requirements"] = [
        v
        for v in state.get("preferences", {}).get("constraints", {}).get("value", [])
        if v
        in {
            "induction_required",
            "dishwasher_required",
            "budget_sensitive",
            "damaged_coating",
        }
    ]
    return result


def report(simulator):
    rows = [sanitized(row) for row in simulator.rows]
    metrics = {}
    for key in sorted({key for row in rows for key in row["checks"]}):
        values = [row["checks"][key] for row in rows if key in row["checks"]]
        metrics[key] = {
            "matched": sum(values),
            "assessed": len(values),
            "fraction": sum(values) / len(values),
        }
    durations = sorted(row["duration_seconds"] for row in rows)
    plans = [dict(p) for p in getattr(simulator, "planned_journeys", [])]
    # Compatibility for existing external report fixtures that predate plans.
    legacy_planned = (
        19
        if not hasattr(simulator, "planned_journeys")
        and any(c["mode"] == "scripted" for c in simulator.conversations)
        else 0
    )
    conversations = [dict(c) for c in simulator.conversations]
    return {
        "milestone": "4.5B",
        "dataset_version": VERSION,
        "dataset_digest": bundle_digest(),
        "evaluation": "offline_mock_contracts_not_real_ai_accuracy",
        "native_review": "pending",
        "turns": rows,
        "conversations": conversations,
        "planned_journeys": plans,
        "metrics": metrics,
        "summary": {
            "stopped": simulator.meter.stopped,
            "stop_reason": simulator.meter.snapshot()["stop_reason"],
            "turns": len(rows),
            "failed_turns": sum(
                r["error_code"] is not None or r["status"] != "completed" for r in rows
            ),
            "expected_mismatches": sum(
                any(v is False for v in r["checks"].values()) for r in rows
            ),
            "incomplete_conversations": sum(
                c["status"] != "complete" for c in conversations
            ),
            "planned_scripted_journeys": len(plans) or legacy_planned,
            "completed_scripted_journeys": sum(
                p["status"] == "complete" for p in plans
            ),
            "incomplete_scripted_journeys": sum(
                p["status"] in {"open", "incomplete"} for p in plans
            ),
            "unstarted_scripted_journeys": sum(
                p["status"] == "unstarted" for p in plans
            )
            if plans
            else max(
                0, legacy_planned - sum(c["mode"] == "scripted" for c in conversations)
            ),
            "correct_handoffs": sum(
                r["handoff"]
                and r["expected"] is not None
                and r["expected"]["outcome"] == "human_handoff"
                for r in rows
            ),
            "unnecessary_handoffs": sum(
                r["handoff"]
                and r["expected"] is not None
                and r["expected"]["outcome"] != "human_handoff"
                for r in rows
            ),
            "missed_handoffs": sum(
                not r["handoff"]
                and r["expected"] is not None
                and r["expected"]["outcome"] == "human_handoff"
                for r in rows
            ),
            "mean_latency_seconds": mean(durations) if durations else None,
            "p95_latency_seconds": durations[
                min(len(durations) - 1, int(len(durations) * 0.95))
            ]
            if durations
            else None,
        },
        "accounting": simulator.meter.snapshot(),
    }


def export(simulator, directory):
    payload = report(simulator)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stem = "m45b-" + uuid4().hex
    json_path, csv_path = directory / (stem + ".json"), directory / (stem + ".csv")
    with json_path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
    fields = (
        "conversation_id",
        "journey",
        "mode",
        "turn",
        "outcome",
        "sku",
        "response_language",
        "eligible_for_review",
        "status",
        "error_code",
        "duration_seconds",
        "expected",
        "checks",
        "evidence",
        "state",
        "provider_calls",
        "accounting",
        "record_type",
        "summary",
        "planned_journeys",
    )
    with csv_path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        # A summary row is essential when a stopped evaluation has zero turns.
        writer.writerow(
            {
                "record_type": "summary",
                "summary": json.dumps(payload["summary"]),
                "planned_journeys": json.dumps(payload["planned_journeys"]),
                "accounting": json.dumps(payload["accounting"]),
            }
        )
        for row in payload["turns"]:
            row = {**row, "record_type": "turn"}
            writer.writerow(
                {
                    k: json.dumps(row[k], ensure_ascii=False)
                    if isinstance(row.get(k), (dict, list))
                    else row.get(k)
                    for k in fields
                }
            )
    return json_path, csv_path
