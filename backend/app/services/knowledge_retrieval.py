"""Approved-only semantic retrieval and explicit operator indexing, never auto-ingestion."""

import hashlib
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import Float, bindparam, or_, select
from sqlalchemy.orm import Session

from app.integrations.ai import Source, Usage
from app.models.domain import KnowledgeChunk, KnowledgeDocument, StorageObject
from app.models.vector import Vector, validate_vector


def content_hash(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RetrievalResult:
    sources: list[Source]
    usage: Usage = field(default_factory=Usage)


class Retriever(Protocol):
    def search(self, query: str) -> RetrievalResult: ...


class EmptyRetriever:
    def search(self, query):
        return RetrievalResult([])


def approved_query():
    return (
        select(KnowledgeChunk, KnowledgeDocument)
        .join(KnowledgeDocument)
        .outerjoin(StorageObject, KnowledgeDocument.storage_id == StorageObject.id)
        .where(
            KnowledgeDocument.status == "approved",
            KnowledgeDocument.approved_by.is_not(None),
            KnowledgeDocument.approved_at.is_not(None),
            or_(
                KnowledgeDocument.storage_id.is_(None),
                StorageObject.deleted_at.is_(None),
            ),
        )
    )


class PgvectorRetriever:
    def __init__(self, engine, embedder, min_score=0.75):
        if not 0 <= min_score <= 1:
            raise ValueError("Invalid retrieval threshold")
        self.engine, self.embedder, self.min_score = engine, embedder, min_score

    def search(self, query):
        with Session(self.engine) as session:
            eligible = (
                approved_query()
                .where(
                    KnowledgeChunk.embedding.is_not(None),
                    KnowledgeChunk.embedding_model == self.embedder.model,
                )
                .limit(1)
            )
            if session.execute(eligible).first() is None:
                return RetrievalResult([])
        embedded = self.embedder.embed(query)
        vector = validate_vector(embedded.value)
        distance = KnowledgeChunk.embedding.op(
            "OPERATOR(public.<=>)", return_type=Float
        )(bindparam("query_vector", vector, type_=Vector()))
        statement = (
            approved_query()
            .add_columns(distance.label("distance"))
            .where(
                KnowledgeChunk.embedding.is_not(None),
                KnowledgeChunk.embedding_model == self.embedder.model,
            )
            .order_by(distance, KnowledgeChunk.id)
            .limit(20)
        )
        with Session(self.engine) as session:
            sources = []
            for chunk, document, dist in session.execute(statement):
                score = max(-1.0, min(1.0, 1 - float(dist)))
                if (
                    score < self.min_score
                    or chunk.embedding_hash != content_hash(chunk.content)
                    or not 1 <= len(chunk.content) <= 2000
                ):
                    continue
                sources.append(
                    Source(
                        str(document.id),
                        str(chunk.id),
                        document.title,
                        chunk.content,
                        chunk.embedding_hash,
                        score,
                    )
                )
                if len(sources) == 3:
                    break
        return RetrievalResult(sources, embedded.usage)


def index_document(engine, document_id, embedder):
    """Requires operator write rights, not granted to runtime. Only approved chunks."""
    with Session(engine) as session:
        rows = session.execute(
            approved_query()
            .where(KnowledgeDocument.id == document_id)
            .order_by(KnowledgeChunk.position)
            .limit(101)
        ).all()
        snapshots = [(chunk.id, chunk.content) for chunk, _ in rows]
    if (
        not snapshots
        or len(snapshots) > 100
        or any(not 1 <= len(c) <= 2000 for _, c in snapshots)
    ):
        raise ValueError("Approved document with 1-100 bounded chunks required")
    vectors = [
        (identifier, body, validate_vector(embedder.embed(body).value))
        for identifier, body in snapshots
    ]
    with Session(engine) as session, session.begin():
        document = session.get(KnowledgeDocument, document_id, with_for_update=True)
        if (
            document.status != "approved"
            or not document.approved_by
            or not document.approved_at
        ):
            raise ValueError("Approval changed during indexing")
        if (
            document.storage_id
            and session.get(StorageObject, document.storage_id).deleted_at
        ):
            raise ValueError("Source withdrawn")
        for identifier, body, vector in vectors:
            chunk = session.get(KnowledgeChunk, identifier, with_for_update=True)
            if chunk is None or chunk.content != body:
                raise ValueError("Content changed during indexing")
            chunk.embedding, chunk.embedding_model, chunk.embedding_hash = (
                vector,
                embedder.model,
                content_hash(body),
            )
    return len(vectors)
