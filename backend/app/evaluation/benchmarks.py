"""Load offline scripted journeys and resolve expectations from canonical facts."""

import json

from app.evaluation.knowledge import DATA, VERSION, records
from app.integrations.conversation import ConversationUnderstanding, DiscoveryDelta


def fact_references():
    result = {}
    for record in records():
        for fact in record["facts"]:
            result.setdefault(record["key"] + ":" + fact["predicate"], fact)
    return result


def journeys():
    source = json.loads((DATA / "journeys-v1.json").read_text(encoding="utf-8"))
    assert source["version"] == VERSION and source["native_review"] == "pending"
    result = []
    for language, messages in source["languages"].items():
        result.append(
            {
                "id": "discovery-" + language,
                "language": language,
                "native_review": "pending",
                "turns": [
                    {
                        "message": messages[0],
                        "delta": {
                            "product_labels": ["Nonstick frying pan"],
                            "requested_information": "warranty",
                        },
                        "expected": {"outcome": "clarification_required"},
                    },
                    {
                        "message": messages[1],
                        "delta": {
                            "action": "refine",
                            "size_cm": 24.0,
                            "requested_information": "warranty",
                        },
                        "expected": {
                            "outcome": "answer",
                            "sku": "TEST-NF-24",
                            "facts": ["TEST-NF-24:warranty:warranty_months"],
                        },
                    },
                    {
                        "message": messages[2],
                        "delta": {
                            "action": "refine",
                            "size_cm": 28.0,
                            "requested_information": "price",
                        },
                        "expected": {
                            "outcome": "answer",
                            "sku": "TEST-NF-28",
                            "facts": ["TEST-NF-28:product:price"],
                        },
                    },
                    {
                        "message": messages[3],
                        "explicit_language": "en",
                        "delta": {
                            "action": "follow_up",
                            "requested_information": "warranty",
                        },
                        "expected": {
                            "outcome": "answer",
                            "language": "en",
                            "sku": "TEST-NF-28",
                            "facts": ["TEST-NF-28:warranty:warranty_months"],
                        },
                    },
                ],
            }
        )
    result.extend(
        {"language": "en", "native_review": "pending", **j}
        for j in source["extra_journeys"]
    )
    references = fact_references()
    for journey in result:
        for turn in journey["turns"]:
            understanding(turn, journey["language"])
            turn["expected"]["canonical_facts"] = [
                references[r] for r in turn["expected"].get("facts", [])
            ]
    return result


def understanding(turn, language):
    delta = {
        "action": "discover",
        "product_labels": [],
        "sku": None,
        "size_cm": None,
        "coating": None,
        "intended_use": None,
        "market": None,
        "constraints": None,
        "constraints_action": "add",
        "requested_predicates": None,
        "requested_information": "general",
        "evidence": [],
    }
    delta.update(turn["delta"])
    return ConversationUnderstanding(
        language=language,
        confidence=0.95,
        explicit_language=turn.get("explicit_language"),
        intent=turn.get("intent", "product_information"),
        discovery=DiscoveryDelta(**delta),
    )
