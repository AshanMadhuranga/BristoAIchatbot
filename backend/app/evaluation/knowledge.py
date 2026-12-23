"""Versioned fictional source data and canonical facts; no provider inference."""

import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.integrations.ai import MockEmbeddingProvider
from app.services.fact_grounding import validate_fact
from app.services.knowledge_lifecycle import digest

VERSION = "1.0.0"
DATA = Path(__file__).parent / "data"


def identifier(key):
    return uuid5(NAMESPACE_URL, f"bristo-m45a:{VERSION}:{key}")


def load_bundle():
    catalogue = json.loads((DATA / "catalogue-v1.json").read_text(encoding="utf-8"))
    knowledge = json.loads((DATA / "knowledge-v1.json").read_text(encoding="utf-8"))
    if (
        len(catalogue["products"]) != 15
        or len({p["sku"] for p in catalogue["products"]}) != 15
        or knowledge["version"] != VERSION
        or knowledge["native_review"] != "pending"
        or any(
            not d["is_test_data"] or d["production_allowed"]
            for d in (catalogue, knowledge)
        )
        or any(
            not p["is_test_data"] or not p["sku"].startswith("TEST-")
            for p in catalogue["products"]
        )
    ):
        raise ValueError("Versioned fictional evaluation bundle required")
    return catalogue, knowledge


def records():
    catalogue, knowledge = load_bundle()
    result = []

    def document(sku, kind, values, conditions=(), scenario="published"):
        key = f"{sku or 'general'}:{kind}"
        facts = []
        if scenario == "conflicting":
            values = [
                *values,
                ("warranty_months", str(int(values[0][1]) + 6), "months"),
            ]
        for predicate, value, unit in values:
            fact_id = (key + ":" + predicate + ":" + str(value)).replace(":", "_")
            quote = f"FICTIONAL {sku or 'general'}: {predicate} = {value} {unit}."
            if conditions:
                quote += " Conditions: " + ", ".join(conditions) + "."
            facts.append(
                validate_fact(
                    {
                        "id": fact_id,
                        "predicate": predicate,
                        "subject": sku or "general",
                        "value": str(value),
                        "unit": unit,
                        "conditions": list(conditions),
                        "chunk_position": 0,
                        "quote": quote,
                    }
                ).model_dump()
            )
        result.append(
            {
                "key": key,
                "sku": sku,
                "kind": kind,
                "scenario": scenario,
                "facts": facts,
                "content": "\n".join(f["quote"] for f in facts),
            }
        )

    for item in catalogue["products"]:
        sku = item["sku"]
        values = [
            ("size_cm", str(item["diameter_cm"]), "cm"),
            ("coating", item["coating"], "text"),
            ("price", str(item["price_lkr"]), "LKR"),
        ]
        values += [
            (p, str(v).lower(), "boolean")
            for p, v in knowledge["compatibility"].get(sku, {}).items()
        ]
        document(sku, "product", values)
        document(
            sku,
            "warranty",
            [("warranty_months", str(item["warranty_months"]), "months")],
            knowledge["warranty_conditions"],
            knowledge["warranty_scenarios"].get(sku, "published"),
        )
        document(sku, "care", [("care", v, "text") for v in knowledge["care"]])
        document(sku, "instructions", [("care", v, "text") for v in knowledge["usage"]])
    document(
        None,
        "delivery",
        [("delivery_available", knowledge["delivery_available"], "boolean")],
    )
    document(
        None,
        "returns",
        [("returns_days", knowledge["returns_days"], "days")],
        knowledge["returns_conditions"],
    )
    document(None, "cooking", [("cooking", v, "text") for v in knowledge["cooking"]])
    return result


def bundle_digest():
    return digest(
        {
            "catalogue": load_bundle()[0],
            "knowledge": load_bundle()[1],
            "records": records(),
        }
    )


def mock_embedder(texts, *, kind="product"):
    # Scripted topic vectors, never a language/retrieval-quality claim.
    position = [
        "product",
        "warranty",
        "care",
        "instructions",
        "delivery",
        "returns",
        "cooking",
    ].index(kind)
    vector = [0.0] * 1536
    vector[position] = 1.0
    return MockEmbeddingProvider({t: vector for t in texts})
