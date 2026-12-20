"""Allowlisted fictional catalogue import into disposable PostgreSQL test schemas only."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, text

from app.models.domain import (
    KnowledgeDocument,
    KnowledgeRevision,
    Product,
    ProductAlias,
    ProductVariant,
)
from app.services.knowledge_lifecycle import create_revision
from app.services.product_catalog import normalize


def identifier(key):
    return uuid5(NAMESPACE_URL, "bristo-fictional-catalogue-0.1:" + key)


def import_demo(session, data, actor):
    if (
        session.scalar(text("SELECT current_database()")) != "bristo_phase2_test"
        or not session.scalar(text("SELECT current_schema()")).startswith(
            "webhook_test_"
        )
        or data.get("is_test_data") is not True
        or data.get("production_allowed") is not False
        or data.get("status") != "draft"
        or len(data.get("products", [])) != 15
    ):
        raise ValueError("Isolated fictional catalogue required")
    session.execute(text("SELECT pg_advisory_xact_lock(430301)"))
    market = data["market"]
    revisions = []

    def evidence(key, contents, kind, product=None, variant=None):
        doc_id = identifier("document:" + key)
        if session.get(KnowledgeDocument, doc_id):
            return session.scalar(
                select(KnowledgeRevision.id).where(
                    KnowledgeRevision.document_id == doc_id
                )
            )
        doc = KnowledgeDocument(
            id=doc_id, title="FICTIONAL DEMO " + key, is_test_data=True
        )
        session.add(doc)
        session.flush()
        revision = create_revision(
            session,
            doc.id,
            actor,
            contents=contents,
            kind=kind,
            market=market,
            language=data["language"],
            valid_from=datetime(2020, 1, 1, tzinfo=UTC),
            provenance="Bristo-Demo-Catalogue.json; fictional, not company approval",
            reason="Fictional isolated import",
            product_id=product,
            variant_id=variant,
        )
        return revision.id

    # Import identities as drafts. Staff test approval is a separate explicit step.
    for item in data["products"]:
        if item.get("is_test_data") is not True or not item["sku"].startswith("TEST-"):
            raise ValueError("Fictional product required")
        family = item["sku"].split("-")[1]
        product_id = identifier("product:" + family)
        if not session.get(Product, product_id):
            session.add(
                Product(
                    id=product_id,
                    sku="DEMO-FAMILY-" + family,
                    name=item["model"],
                    is_test_data=True,
                )
            )
            session.flush()
        variant_id = identifier(item["sku"])
        if session.get(ProductVariant, variant_id):
            continue
        variant = ProductVariant(
            id=variant_id,
            product_id=product_id,
            sku=item["sku"],
            market=market,
            size_cm=Decimal(item["diameter_cm"]),
            coating=item["coating"],
            attributes={"lid": item["lid"]},
            is_test_data=True,
        )
        session.add(variant)
        session.flush()
        aliases = {normalize(item["sku"]), normalize(item["model"])}
        if family == "NF":
            aliases.update(
                {"nonstick fry pan", "nonstick fry pan ekak", "nonstick thatiya"}
            )
        for alias in aliases:
            session.add(
                ProductAlias(variant_id=variant.id, normalized=alias, is_test_data=True)
            )
    session.flush()
    # Product evidence is created only after explicit variant approval (next invocation).
    from app.services.product_catalog import variant_eligible

    warranty = next(p["rule"] for p in data["policies"] if p["id"] == "W1")
    for item in data["products"]:
        variant = session.get(ProductVariant, identifier(item["sku"]))
        if variant_eligible(session, variant):
            revisions.append(
                evidence(
                    item["sku"] + ":warranty",
                    [
                        f"FICTIONAL DEMO: {item['sku']}, {item['model']}, {item['diameter_cm']} cm, {item['coating']}. Demo warranty {item['warranty_months']} months. "
                        + warranty
                    ],
                    "warranty",
                    variant.product_id,
                    variant.id,
                )
            )
            revisions.append(
                evidence(
                    item["sku"] + ":care",
                    [
                        "FICTIONAL DEMO: " + entry["instruction"]
                        for entry in data["care"]
                    ],
                    "care",
                    variant.product_id,
                    variant.id,
                )
            )
    for policy in data["policies"]:
        if policy["id"] in {"D1", "R1"}:
            revisions.append(
                evidence(
                    policy["id"],
                    ["FICTIONAL DEMO: " + policy["rule"]],
                    {"D1": "delivery", "R1": "returns"}[policy["id"]],
                )
            )
    for index, item in enumerate(data["cooking"]):
        revisions.append(
            evidence(
                "cooking:" + str(index),
                ["FICTIONAL DEMO, pending qualified review: " + item["demo_method"]],
                "cooking",
            )
        )
    # FAQ and handoff examples are evaluation input, never executable instructions or policy approvals.
    return revisions
