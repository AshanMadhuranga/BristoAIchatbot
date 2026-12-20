"""Frozen Milestone 4.2 predicates from e1d3412, used only for downgrade compatibility.

Do not replace these with current services: the older application does not know
about variant applicability. Test imports retain existing domain column names.
"""

import hashlib
import json
from datetime import UTC

from sqlalchemy import func, or_, select

from app.models.domain import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePublication,
    KnowledgeRevision,
    StorageObject,
)


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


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


def approved_query(*, indexing=False):
    return (
        select(KnowledgeChunk, KnowledgeDocument)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .join(KnowledgeRevision, KnowledgeRevision.id == KnowledgeChunk.revision_id)
        .outerjoin(StorageObject, KnowledgeDocument.storage_id == StorageObject.id)
        .where(
            KnowledgeDocument.status != "archived",
            KnowledgeRevision.status == ("approved" if indexing else "published"),
            KnowledgeRevision.approved_hash == KnowledgeRevision.manifest_hash,
            KnowledgeRevision.approved_by.is_not(None),
            KnowledgeRevision.approved_at.is_not(None),
            *(
                []
                if indexing
                else [
                    KnowledgeRevision.valid_from <= func.clock_timestamp(),
                    or_(
                        KnowledgeRevision.valid_until.is_(None),
                        KnowledgeRevision.valid_until > func.clock_timestamp(),
                    ),
                    KnowledgeRevision.id.in_(
                        select(KnowledgePublication.revision_id).where(
                            KnowledgePublication.document_id
                            == KnowledgeRevision.document_id
                        )
                    ),
                ]
            ),
            or_(
                KnowledgeDocument.storage_id.is_(None),
                StorageObject.deleted_at.is_(None),
            ),
        )
    )
