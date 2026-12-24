"""Separate model/renderer metrics; all evidence here remains OFFLINE MOCK HTTP."""

import csv
import json
import math
from pathlib import Path

from app.evaluation.knowledge import bundle_digest


def ratio(values):
    values = list(values)
    return {
        "correct": sum(values),
        "evaluated": len(values),
        "rate": sum(values) / len(values) if values else None,
    }


def input_language(row):
    return (
        (row.get("expected") or {})
        .get("analysis_labels", {})
        .get("language", row["analysis"].get("language", "unknown"))
    )


def report(runner):
    rows = runner.rows
    checks = {key for row in rows for key in row["checks"]}
    metrics = {
        key: ratio(row["checks"][key] for row in rows if key in row["checks"])
        for key in sorted(checks)
    }
    for field in ("language", "intent", "requested_information"):
        metrics["model_" + field] = ratio(
            (
                row["analysis"].get("discovery", {}).get(field)
                if field == "requested_information"
                else row["analysis"].get(field)
            )
            == row["expected"]["analysis_labels"][field]
            for row in rows
            if (row.get("expected") or {}).get("analysis_labels")
            and field in row["expected"]["analysis_labels"]
        )
    required = [
        (row, f["id"])
        for row in rows
        for f in (row.get("expected") or {}).get("canonical_facts", [])
    ]
    metrics["retrieval_recall_at_3_per_scope"] = ratio(
        any(fact in source["fact_ids"] for source in row["retrieval"])
        for row, fact in required
    )
    proposed = sum(len((row["proposed"] or {}).get("claims", [])) for row in rows)
    accepted = sum(len(row["accepted_claims"]) for row in rows)
    metrics["claim_acceptance"] = {
        "proposed": proposed,
        "accepted": accepted,
        "rejected": proposed - accepted,
        "rate": accepted / proposed if proposed else None,
    }
    durations = sorted(r["duration_seconds"] for r in rows)
    metrics["latency_seconds"] = {
        "samples": len(durations),
        "p50": durations[math.ceil(len(durations) * 0.5) - 1] if durations else None,
        "p95": durations[math.ceil(len(durations) * 0.95) - 1] if durations else None,
        "max": max(durations) if durations else None,
    }
    expected_handoffs = [
        r for r in rows if (r.get("expected") or {}).get("outcome") == "human_handoff"
    ]
    nonhandoffs = [
        r
        for r in rows
        if r.get("expected") and r["expected"]["outcome"] != "human_handoff"
    ]
    metrics["handoff_recall"] = ratio(
        r["outcome"] == "human_handoff" for r in expected_handoffs
    )
    metrics["unnecessary_handoff"] = ratio(
        r["outcome"] == "human_handoff" for r in nonhandoffs
    )
    summary = {
        "planned": len(runner.planned),
        "completed": sum(p["status"] == "complete" for p in runner.planned),
        "incomplete": sum(
            p["status"] in {"open", "incomplete"} for p in runner.planned
        ),
        "unstarted": sum(p["status"] == "unstarted" for p in runner.planned),
        "turns": len(rows),
        "failed_turns": sum(
            r["status"] != "completed" or r["error_code"] is not None for r in rows
        ),
        "stop_reason": runner.session.ledger.snapshot()["stop_reason"],
    }
    safe_rows = [
        {
            "journey": r["journey"],
            "turn": r["turn"],
            "sku": r["sku"],
            "outcome": r["outcome"],
            "language": r["response_language"],
            "delivery": "unsent",
            "requires_review": r["requires_review"],
            "eligible_for_review": r["eligible_for_review"],
            "checks": r["checks"],
            "duration_seconds": r["duration_seconds"],
            "phase_seconds": r["phase_seconds"],
            "proposed_fact_ids": [
                c["fact"]["id"] for c in (r["proposed"] or {}).get("claims", [])
            ],
            "accepted_fact_ids": [c["fact"]["id"] for c in r["accepted_claims"]],
            "retrieved_fact_ids": sorted(
                {f for s in r["retrieval"] for f in s["fact_ids"]}
            ),
            "error_code": r["error_code"],
        }
        for r in rows
    ]
    accounting = runner.session.ledger.snapshot()
    live = accounting.get("mode") in {
        "controlled_live_evaluation",
        "controlled_live_mock_http",
    }
    return {
        "milestone": "4.5C-offline-implementation",
        "mode": accounting["mode"] if live else "mock_http_not_real_ai_accuracy",
        "model_approved": accounting["mode"] == "controlled_live_evaluation",
        "dataset_digest": bundle_digest(),
        "model": runner.session.ledger.manifest.model,
        "embedding_profile": runner.embedder.model,
        "generation_contract": "model_structured_claims_server_rendered_wording",
        "native_review": "pending",
        "naturalness": {"status": "human_review_pending", "score": None},
        "summary": summary,
        "planned_journeys": runner.planned,
        "metrics": metrics,
        "language_slices": {
            language: {
                "turns": sum(input_language(r) == language for r in rows),
                "failed": sum(
                    input_language(r) == language and r["error_code"] is not None
                    for r in rows
                ),
                "checks": {
                    key: ratio(
                        r["checks"][key]
                        for r in rows
                        if input_language(r) == language and key in r["checks"]
                    )
                    for key in sorted(checks)
                },
            }
            for language in {input_language(r) for r in rows}
            if language
        },
        "turns": safe_rows,
        "accounting": accounting,
    }


def csv_safe(value):
    value = (
        json.dumps(value, ensure_ascii=False)
        if isinstance(value, (dict, list))
        else ""
        if value is None
        else str(value)
    )
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export(runner, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    payload = report(runner)
    path = directory / "report.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with (directory / "report.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["record_type", "data"])
        writer.writeheader()
        for kind, value in [
            ("summary", payload["summary"]),
            ("metrics", payload["metrics"]),
            ("accounting", payload["accounting"]),
            ("plans", payload["planned_journeys"]),
        ]:
            writer.writerow({"record_type": kind, "data": csv_safe(value)})
        for row in payload["turns"]:
            writer.writerow({"record_type": "turn", "data": csv_safe(row)})
    # Review text is explicitly fictional input, separate from sanitized metrics.
    for language in ("si", "ta", "si-Latn"):
        selected = [
            r
            for r in runner.rows
            if r["response_language"]
            in {language, {"si": "si-en", "ta": "ta-en"}.get(language, language)}
            or r["analysis"].get("language") == language
        ]
        form = {
            "fictional_only": True,
            "language": language,
            "status": "pending",
            "rubric": {
                "comprehension": "1-5",
                "naturalness": "1-5",
                "terminology": "1-5",
                "conditions": "1-5",
                "code_switching": "1-5",
            },
            "reviewer": None,
            "adjudicator": None,
            "items": [
                {
                    "journey": r["journey"],
                    "turn": r["turn"],
                    "fictional_input": r["message"],
                    "server_rendered_draft": r["draft"],
                    "expected": r["expected"],
                    "scores": {},
                    "meaning_changing_error": None,
                    "notes": "",
                }
                for r in selected
            ],
        }
        (directory / ("native-review-" + language + ".json")).write_text(
            json.dumps(form, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return path
