"""Authorized operator lifecycle. Caller supplies an operator Session and transaction."""

import hashlib
import json
from datetime import UTC

from sqlalchemy import func, select, text

from app.models.domain import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePublication,
    KnowledgeReviewEvent,
    KnowledgeRevision,
    Product,
    ProductCategory,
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
    category_id=None,
    provenance,
    reason,
    conflict=False,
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
            and not (product_id or category_id)
        )
        or (kind == "cooking" and (product_id or category_id))
    ):
        raise ValueError("Invalid knowledge applicability or content")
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
        "product_id": str(product_id) if product_id else None,
        "category_id": str(category_id) if category_id else None,
        "provenance": provenance,
        "conflict": bool(conflict),
    }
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


def intact(session, revision):
    chunks = session.scalars(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.revision_id == revision.id)
        .order_by(KnowledgeChunk.position)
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
    return (
        digest(m) == revision.manifest_hash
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


def publication_ready(session, revision, now):
    chunks = session.scalars(
        select(KnowledgeChunk).where(KnowledgeChunk.revision_id == revision.id)
    ).all()
    return (
        intact(session, revision)
        and not revision.manifest["conflict"]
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
    now = session.scalar(select(func.clock_timestamp()))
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
        revision.approved_by, revision.approved_at, revision.approved_hash = (
            actor,
            now,
            revision.manifest_hash,
        )
    if target == "published":
        now = session.scalar(select(func.clock_timestamp()))
        current = publication.revision_id if publication else None
        if doc.status == "archived":
            raise ValueError("Document retired")
        if current != expected_publication or not publication_ready(
            session, revision, now
        ):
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
    snapshot = session.get(KnowledgeRevision, revision_id)
    if snapshot is None:
        return False
    evidence_lock(session, snapshot.document_id, shared=True)
    revision = session.get(KnowledgeRevision, revision_id, populate_existing=True)
    publication = session.scalar(
        select(KnowledgePublication)
        .where(KnowledgePublication.document_id == revision.document_id)
        .execution_options(populate_existing=True)
    )
    return (
        publication is not None
        and publication.revision_id == revision.id
        and revision.status == "published"
        and publication_ready(
            session, revision, session.scalar(select(func.clock_timestamp()))
        )
    )
