"""Authorized operator lifecycle. Caller supplies an operator Session and transaction."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select, text

from app.models.domain import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePublication,
    KnowledgeReviewEvent,
    KnowledgeRevision,
    Product,
    ProductCategory,
    ProductVariant,
    StaffUser,
    StorageObject,
)

KINDS = {
    "product",
    "instructions",
    "warranty",
    "returns",
    "delivery",
    "care",
    "cooking",
}
LANGUAGES = {"en", "si", "ta", "si-en", "ta-en", "si-Latn"}


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def lock_document(session, document_id):
    doc = session.get(
        KnowledgeDocument, document_id, with_for_update=True, populate_existing=True
    )
    if doc is None:
        raise ValueError("Document required")
    evidence_lock(session, document_id)
    return doc


def evidence_lock(session, document_id, *, shared=False):
    key = int.from_bytes(
        hashlib.sha256(("bristo:knowledge:" + str(document_id)).encode()).digest()[:8],
        "big",
        signed=True,
    )
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    session.execute(text(f"SELECT {function}(:key)"), {"key": key})


def catalogue_lock(session, variant_id):
    session.execute(
        text(
            "SELECT pg_advisory_xact_lock_shared(hashtextextended('bristo:variant:' || :identifier, 0))"
        ),
        {"identifier": str(variant_id)},
    )


def validate_review(session, actor, reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError("Bounded review reason required")
    if session.get(StaffUser, actor) is None:
        raise ValueError("Operator identity required")


def event(session, revision, actor, action, reason):
    session.add(
        KnowledgeReviewEvent(
            revision_id=revision.id,
            actor_id=actor,
            action=action,
            reason=reason,
            manifest_hash=revision.manifest_hash,
            is_test_data=revision.is_test_data,
        )
    )


def create_revision(
    session,
    document_id,
    actor,
    *,
    contents,
    kind,
    market,
    language,
    valid_from,
    valid_until=None,
    product_id=None,
    variant_id=None,
    category_id=None,
    provenance,
    reason,
    conflict=False,
    facts=None,
):
    validate_review(session, actor, reason)
    doc = lock_document(session, document_id)
    if (
        kind not in KINDS
        or language not in LANGUAGES
        or not market
        or len(market) > 32
        or not provenance
        or len(provenance) > 1000
        or not 1 <= len(contents) <= 100
        or any(not isinstance(c, str) or not 1 <= len(c) <= 2000 for c in contents)
        or valid_from.tzinfo is None
        or (
            valid_until is not None
            and (valid_until.tzinfo is None or valid_until <= valid_from)
        )
        or (
            kind in {"instructions", "care", "product"}
            and not (product_id or category_id or variant_id)
        )
        or (kind == "cooking" and (product_id or category_id or variant_id))
    ):
        raise ValueError("Invalid knowledge applicability or content")
    variant_hash = None
    if variant_id:
        from app.models.domain import ProductVariant
        from app.services.product_catalog import variant_eligible

        variant = session.get(ProductVariant, variant_id)
        if (
            not variant_eligible(session, variant, lock=True)
            or variant.market != market
        ):
            raise ValueError("Approved applicable variant required")
        parent = session.get(Product, variant.product_id)
        if (product_id and product_id != parent.id) or (
            category_id and category_id != parent.category_id
        ):
            raise ValueError("Variant applicability mismatch")
        product_id, category_id = parent.id, parent.category_id
        variant_hash = variant.approved_hash
    if product_id and session.get(Product, product_id) is None:
        raise ValueError("Product required")
    if category_id and session.get(ProductCategory, category_id) is None:
        raise ValueError("Category required")
    storage = session.get(StorageObject, doc.storage_id) if doc.storage_id else None
    if doc.storage_id and (storage is None or storage.deleted_at):
        raise ValueError("Source unavailable")
    manifest = {
        "contents": list(contents),
        "storage_id": str(storage.id) if storage else None,
        "storage_sha256": storage.sha256 if storage else None,
        "title": doc.title,
        "kind": kind,
        "market": market,
        "language": language,
        "valid_from": valid_from.astimezone(UTC).isoformat(),
        "valid_until": valid_until.astimezone(UTC).isoformat() if valid_until else None,
        "variant_id": str(variant_id) if variant_id else None,
        "variant_hash": variant_hash,
        "product_id": str(product_id) if product_id else None,
        "category_id": str(category_id) if category_id else None,
        "provenance": provenance,
        "conflict": bool(conflict),
    }
    if facts is not None:
        from app.services.fact_grounding import validate_fact

        approved_facts = [validate_fact(fact) for fact in facts]
        if len(approved_facts) > 30 or len({fact.id for fact in approved_facts}) != len(
            approved_facts
        ):
            raise ValueError("Bounded unique fact identifiers required")
        subject = (
            session.get(ProductVariant, variant_id).sku
            if variant_id
            else session.get(Product, product_id).sku
            if product_id
            else "general"
        )
        for fact in approved_facts:
            if (
                fact.subject != subject
                or fact.chunk_position >= len(contents)
                or fact.quote not in contents[fact.chunk_position]
            ):
                raise ValueError("Fact scope or evidence mismatch")
            kinds_by_predicate = {
                "size_cm": {"product"},
                "coating": {"product"},
                "warranty_months": {"warranty"},
                "price": {"product"},
                "returns_days": {"returns"},
                "delivery_available": {"delivery"},
                "care": {"care", "instructions"},
                "cooking": {"cooking"},
                "induction_compatible": {"product", "instructions"},
                "dishwasher_safe": {"product", "care", "instructions"},
            }
            if kind not in kinds_by_predicate[fact.predicate]:
                raise ValueError("Canonical fact kind mismatch")
            if (
                fact.predicate
                in {
                    "price",
                    "size_cm",
                    "coating",
                    "induction_compatible",
                    "dishwasher_safe",
                }
                and not variant_id
            ):
                raise ValueError("Variant-specific canonical fact required")
            if variant_id and (
                (
                    fact.predicate == "size_cm"
                    and float(fact.value) != float(variant.size_cm)
                )
                or (
                    fact.predicate == "coating"
                    and fact.value.casefold() != variant.coating.casefold()
                )
            ):
                raise ValueError("Canonical fact differs from approved variant")
            if fact.predicate in {"induction_compatible", "dishwasher_safe"} and (
                type(variant.attributes.get(fact.predicate)) is not bool
                or variant.attributes[fact.predicate] != (fact.value == "true")
            ):
                raise ValueError(
                    "Compatibility fact requires an approved matching attribute"
                )
        manifest["facts"] = [fact.model_dump() for fact in approved_facts]
    revision = KnowledgeRevision(
        document_id=doc.id,
        manifest=manifest,
        manifest_hash=digest(manifest),
        kind=kind,
        market=market,
        language=language,
        valid_from=valid_from,
        valid_until=valid_until,
        product_id=product_id,
        variant_id=variant_id,
        category_id=category_id,
        is_test_data=doc.is_test_data,
    )
    session.add(revision)
    session.flush()
    start = (
        session.scalar(
            select(func.coalesce(func.max(KnowledgeChunk.position), -1)).where(
                KnowledgeChunk.document_id == doc.id
            )
        )
        + 1
    )
    for index, body in enumerate(contents):
        session.add(
            KnowledgeChunk(
                document_id=doc.id,
                revision_id=revision.id,
                position=start + index,
                content=body,
                is_test_data=doc.is_test_data,
            )
        )
    session.flush()
    event(session, revision, actor, "draft", reason)
    return revision


def intact(session, revision, *, catalogue_locked=False):
    chunks = session.scalars(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.revision_id == revision.id)
        .order_by(KnowledgeChunk.position)
        .execution_options(populate_existing=True)
    ).all()
    m = revision.manifest
    from uuid import UUID

    storage = (
        session.get(StorageObject, UUID(m["storage_id"]), populate_existing=True)
        if m.get("storage_id")
        else None
    )
    if m.get("storage_id") and (
        storage is None or storage.deleted_at or storage.sha256 != m["storage_sha256"]
    ):
        return False
    if revision.variant_id:
        from app.services.product_catalog import variant_eligible

        variant = session.get(
            ProductVariant, revision.variant_id, populate_existing=True
        )
        if (
            not variant_eligible(session, variant, lock=not catalogue_locked)
            or variant.approved_hash != m.get("variant_hash")
            or variant.market != revision.market
        ):
            return False
    return (
        str(revision.variant_id or "") == str(m.get("variant_id") or "")
        and digest(m) == revision.manifest_hash
        and [c.content for c in chunks] == m["contents"]
        and all(c.document_id == revision.document_id for c in chunks)
        and revision.kind == m["kind"]
        and revision.market == m["market"]
        and revision.language == m["language"]
        and str(revision.product_id or "") == str(m["product_id"] or "")
        and str(revision.category_id or "") == str(m["category_id"] or "")
        and revision.valid_from.astimezone(UTC).isoformat() == m["valid_from"]
        and (
            revision.valid_until.astimezone(UTC).isoformat()
            if revision.valid_until
            else None
        )
        == m["valid_until"]
    )


def _ready_at(revision, chunks, now):
    """Pure checks: callers establish integrity/locks before their clock sample."""
    return bool(
        not revision.manifest["conflict"]
        and revision.approved_hash == revision.manifest_hash
        and revision.approved_by
        and revision.approved_at
        and revision.valid_from <= now
        and (revision.valid_until is None or revision.valid_until > now)
        and chunks
        and len({c.embedding_model for c in chunks}) == 1
        and all(
            c.embedding is not None
            and c.embedding_model
            and c.embedding_hash == hashlib.sha256(c.content.encode()).hexdigest()
            for c in chunks
        )
    )


def publication_ready(session, revision):
    # Callers hold the document evidence lock. intact acquires the catalogue
    # lock next; time must be sampled after that potentially blocking operation.
    if not intact(session, revision):
        return False
    revision = session.get(KnowledgeRevision, revision.id, populate_existing=True)
    chunks = session.scalars(
        select(KnowledgeChunk).where(KnowledgeChunk.revision_id == revision.id)
    ).all()
    now = session.scalar(select(func.clock_timestamp()))
    return _ready_at(revision, chunks, now)


@dataclass(frozen=True)
class EvidenceBatch:
    """Ephemeral snapshot, not approval. Caller holds the transaction until decision."""

    documents: dict
    revisions: dict
    chunks: dict
    valid_revisions: frozenset
    checked_at: datetime | None
    valid_variants: frozenset = frozenset()
    variants: dict = field(default_factory=dict)
    products: dict = field(default_factory=dict)


def published_batch(
    session, revision_ids, *, document_ids=(), chunk_ids=(), variant_ids=()
):
    """Lock bounded caller evidence: all documents (UUID order), then all variants.

    Normal writers own one document or variant per transaction. Never acquire a
    new document after catalogue locks, and never call a provider in this scope.
    Identity bindings are immutable; unexpected changes fail closed rather than
    extending the lock set out of order. Expiry uses one post-lock clock sample.
    """
    ids, docs, requested_chunks = set(revision_ids), set(document_ids), set(chunk_ids)
    links = (
        session.execute(
            select(
                KnowledgeChunk.id,
                KnowledgeChunk.document_id,
                KnowledgeChunk.revision_id,
            ).where(KnowledgeChunk.id.in_(requested_chunks))
        ).all()
        if requested_chunks
        else []
    )
    ids.update(row.revision_id for row in links if row.revision_id)
    docs.update(row.document_id for row in links)
    if not ids and not variant_ids:
        return EvidenceBatch({}, {}, {}, frozenset(), None)
    bindings = {
        row.id: (row.document_id, row.variant_id)
        for row in session.execute(
            select(
                KnowledgeRevision.id,
                KnowledgeRevision.document_id,
                KnowledgeRevision.variant_id,
            ).where(KnowledgeRevision.id.in_(ids))
        )
    }
    docs.update(document for document, _ in bindings.values())
    for identifier in sorted(docs, key=str):
        evidence_lock(session, identifier, shared=True)
    variants = {variant for _, variant in bindings.values() if variant} | set(
        variant_ids
    )
    for identifier in sorted(variants, key=str):
        catalogue_lock(session, identifier)

    # Refresh every identity-map object only after the complete lock set is held.
    def fresh(model, condition):
        return session.scalars(
            select(model).where(condition).execution_options(populate_existing=True)
        ).all()

    documents = {
        row.id: row for row in fresh(KnowledgeDocument, KnowledgeDocument.id.in_(docs))
    }
    revisions = {
        row.id: row for row in fresh(KnowledgeRevision, KnowledgeRevision.id.in_(ids))
    }
    chunks = {
        row.id: row
        for row in fresh(
            KnowledgeChunk,
            KnowledgeChunk.revision_id.in_(ids)
            | KnowledgeChunk.id.in_(requested_chunks),
        )
    }
    publications = {
        row.document_id: row
        for row in fresh(
            KnowledgePublication, KnowledgePublication.document_id.in_(docs)
        )
    }
    variant_rows = {
        row.id: row for row in fresh(ProductVariant, ProductVariant.id.in_(variants))
    }
    products = {
        row.id: row
        for row in fresh(
            Product, Product.id.in_({v.product_id for v in variant_rows.values()})
        )
    }
    storage_ids = {row.storage_id for row in documents.values() if row.storage_id}
    storage = {
        row.id: row for row in fresh(StorageObject, StorageObject.id.in_(storage_ids))
    }
    grouped = {}
    for chunk in chunks.values():
        grouped.setdefault(chunk.revision_id, []).append(chunk)
    integrity = {
        identifier: bindings.get(identifier)
        == (revision.document_id, revision.variant_id)
        and intact(session, revision, catalogue_locked=True)
        for identifier, revision in revisions.items()
    }
    from app.services.product_catalog import variant_eligible

    valid_variants = frozenset(
        identifier
        for identifier in variants
        if variant_eligible(session, variant_rows.get(identifier))
    )
    now = session.scalar(select(func.clock_timestamp()))
    # No further locks or database reads after this sample.
    valid = set()
    for identifier, revision in revisions.items():
        document = documents.get(revision.document_id)
        publication = publications.get(revision.document_id)
        source = (
            storage.get(document.storage_id)
            if document and document.storage_id
            else None
        )
        if (
            document
            and document.status != "archived"
            and (not document.storage_id or (source and not source.deleted_at))
            and publication
            and publication.revision_id == identifier
            and revision.status == "published"
            and integrity[identifier]
            and _ready_at(revision, grouped.get(identifier, []), now)
        ):
            valid.add(identifier)
    return EvidenceBatch(
        documents,
        revisions,
        chunks,
        frozenset(valid),
        now,
        valid_variants,
        variant_rows,
        products,
    )


def transition_revision(
    session, revision_id, actor, target, reason, *, expected_publication=None
):
    validate_review(session, actor, reason)
    snapshot = session.get(KnowledgeRevision, revision_id)
    if snapshot is None:
        raise ValueError("Revision required")
    doc = lock_document(session, snapshot.document_id)
    revision = session.get(
        KnowledgeRevision, revision_id, with_for_update=True, populate_existing=True
    )
    transitions = {
        "draft": {"in_review", "retired"},
        "in_review": {"approved", "retired"},
        "approved": {"published", "retired"},
        "published": {"retired"},
        "superseded": {"retired"},
        "retired": set(),
    }
    if target not in transitions[revision.status] or (
        target != "retired" and not intact(session, revision)
    ):
        raise ValueError("Invalid lifecycle transition or manifest")
    publication = session.scalar(
        select(KnowledgePublication)
        .where(KnowledgePublication.document_id == doc.id)
        .with_for_update()
    )
    if target == "approved":
        if revision.manifest["conflict"]:
            raise ValueError("Unresolved conflict")
        now = session.scalar(select(func.clock_timestamp()))
        revision.approved_by, revision.approved_at, revision.approved_hash = (
            actor,
            now,
            revision.manifest_hash,
        )
    if target == "published":
        current = publication.revision_id if publication else None
        if doc.status == "archived":
            raise ValueError("Document retired")
        if current != expected_publication or not publication_ready(session, revision):
            raise ValueError("Publication changed or revision not ready")
        if publication:
            old = session.get(KnowledgeRevision, current, with_for_update=True)
            old.status = "superseded"
            event(session, old, actor, "superseded", reason)
            publication.revision_id = revision.id
        else:
            session.add(
                KnowledgePublication(
                    document_id=doc.id,
                    revision_id=revision.id,
                    is_test_data=revision.is_test_data,
                )
            )
    if target == "retired" and publication and publication.revision_id == revision.id:
        session.delete(publication)
    revision.status = target
    event(session, revision, actor, target, reason)
    session.flush()
    return revision


def published_now(session, revision_id):
    return revision_id in published_batch(session, [revision_id]).valid_revisions
