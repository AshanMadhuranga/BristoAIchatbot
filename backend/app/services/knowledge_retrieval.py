"""Approved-only semantic retrieval and explicit operator indexing, never auto-ingestion."""

import hashlib
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import Float, bindparam, func, literal_column, or_, select
from sqlalchemy.orm import Session

from app.integrations.ai import Source, Usage
from app.models.domain import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePublication,
    KnowledgeRevision,
    StorageObject,
)
from app.models.vector import Vector, validate_vector
from app.services.knowledge_lifecycle import intact, lock_document, published_batch


def content_hash(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RetrievalResult:
    sources: list[Source]
    usage: Usage = field(default_factory=Usage)
    outcome: str | None = None
    reason: str | None = None


class Retriever(Protocol):
    def search(self, query: str) -> RetrievalResult: ...


class EmptyRetriever:
    def search(self, query):
        return RetrievalResult([])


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


class PgvectorRetriever:
    def __init__(
        self,
        engine,
        embedder,
        min_score=0.75,
        *,
        market="fictional",
        language="en",
        product_id=None,
        variant_id=None,
        lexical=False,
        category_id=None,
        kinds=None,
        observer=None,
    ):
        if not 0 <= min_score <= 1:
            raise ValueError("Invalid retrieval threshold")
        self.engine, self.embedder, self.min_score = engine, embedder, min_score
        self.market, self.language, self.product_id, self.category_id = (
            market,
            language,
            product_id,
            category_id,
        )
        self.variant_id, self.lexical = variant_id, lexical
        self.observer = observer
        self.kinds = kinds or {
            "product",
            "instructions",
            "warranty",
            "returns",
            "delivery",
            "care",
        }
        # Cooking requires an explicit request scoped solely to general guidance.
        if "cooking" in self.kinds and self.kinds != {"cooking"}:
            raise ValueError("Cooking retrieval must be separately scoped")

    def query(self):
        return approved_query().where(
            or_(
                KnowledgeRevision.variant_id.is_(None),
                KnowledgeRevision.variant_id == self.variant_id,
            ),
            KnowledgeRevision.market == self.market,
            KnowledgeRevision.language == self.language,
            KnowledgeRevision.kind.in_(self.kinds),
            or_(
                KnowledgeRevision.product_id.is_(None),
                KnowledgeRevision.product_id == self.product_id,
            ),
            or_(
                KnowledgeRevision.category_id.is_(None),
                KnowledgeRevision.category_id == self.category_id,
            ),
        )

    def search(self, query):
        with Session(self.engine) as session:
            eligible = (
                self.query()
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
        lexical_rank = func.ts_rank_cd(
            func.to_tsvector(literal_column("'simple'"), KnowledgeChunk.content),
            func.plainto_tsquery(literal_column("'simple'"), query),
        )
        rank = (
            (1 - distance) + 0.05 * func.least(lexical_rank, 1.0)
            if self.lexical
            else 1 - distance
        )
        statement = (
            self.query()
            .add_columns(distance.label("distance"))
            .where(
                KnowledgeChunk.embedding.is_not(None),
                KnowledgeChunk.embedding_model == self.embedder.model,
            )
            .order_by(rank.desc(), KnowledgeChunk.id)
            .limit(20)
        )
        with Session(self.engine) as session:
            candidates = [
                (chunk.id, document.id, chunk.revision_id, dist)
                for chunk, document, dist in session.execute(statement)
            ]
            batch = published_batch(
                session,
                [revision for _, _, revision, _ in candidates],
                document_ids=[document for _, document, _, _ in candidates],
                chunk_ids=[chunk for chunk, _, _, _ in candidates],
            )
            sources = []
            for chunk_id, document_id, revision_id, dist in candidates:
                chunk = batch.chunks.get(chunk_id)
                revision = batch.revisions.get(revision_id)
                document = batch.documents.get(document_id)
                score = max(-1.0, min(1.0, 1 - float(dist)))
                if (
                    revision_id not in batch.valid_revisions
                    or not chunk
                    or not document
                    or not revision
                    or chunk.document_id != document_id
                    or chunk.revision_id != revision_id
                    or not self.applicable(revision)
                    or score < self.min_score
                    or chunk.embedding is None
                    or chunk.embedding_model != self.embedder.model
                    or chunk.embedding_hash != content_hash(chunk.content)
                    or not 1 <= len(chunk.content) <= 2000
                ):
                    continue
                sources.append(
                    Source(
                        str(document.id),
                        str(chunk.id),
                        revision.manifest["title"],
                        chunk.content,
                        chunk.embedding_hash,
                        score,
                        str(chunk.revision_id),
                        revision.manifest_hash,
                        tuple(
                            fact
                            for fact in revision.manifest.get("facts", [])
                            if fact.get("quote") in chunk.content
                            and fact.get("chunk_position")
                            == chunk.position
                            - min(
                                c.position
                                for c in batch.chunks.values()
                                if c.revision_id == revision.id
                            )
                        ),
                        revision.manifest["valid_from"],
                        revision.manifest["valid_until"],
                    )
                )
                if len(sources) == 3:
                    break
        if self.observer is not None:
            self.observer(sources)
        return RetrievalResult(sources, embedded.usage)

    def applicable(self, revision):
        """Recheck structured scope on the refreshed, locked evidence snapshot."""
        return (
            revision.market == self.market
            and revision.language == self.language
            and revision.kind in self.kinds
            and revision.variant_id in (None, self.variant_id)
            and revision.product_id in (None, self.product_id)
            and revision.category_id in (None, self.category_id)
        )


def index_document(engine, document_id, embedder):
    """Requires operator write rights, not granted to runtime. Only approved chunks."""
    with Session(engine) as session:
        rows = session.execute(
            approved_query(indexing=True)
            .where(KnowledgeDocument.id == document_id)
            .order_by(KnowledgeChunk.position)
            .limit(101)
        ).all()
        if any(
            not intact(session, session.get(KnowledgeRevision, chunk.revision_id))
            for chunk, _ in rows
        ):
            raise ValueError("Revision content differs from approval")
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
        document = lock_document(session, document_id)
        revision = session.scalar(
            select(KnowledgeRevision).where(
                KnowledgeRevision.document_id == document_id,
                KnowledgeRevision.status == "approved",
            )
        )
        if revision is None or not intact(session, revision):
            raise ValueError("Approval changed during indexing")
        if (
            document.storage_id
            and session.get(StorageObject, document.storage_id).deleted_at
        ):
            raise ValueError("Source withdrawn")
        for identifier, body, vector in vectors:
            chunk = session.get(KnowledgeChunk, identifier, with_for_update=True)
            evidence = (
                session.get(
                    KnowledgeRevision, chunk.revision_id, populate_existing=True
                )
                if chunk
                else None
            )
            if (
                chunk is None
                or chunk.content != body
                or evidence.status != "approved"
                or evidence.approved_hash != evidence.manifest_hash
                or not intact(session, evidence)
            ):
                raise ValueError("Content changed during indexing")
            chunk.embedding, chunk.embedding_model, chunk.embedding_hash = (
                vector,
                embedder.model,
                content_hash(body),
            )
    return len(vectors)


class ProductAwareRetriever:
    """Explicit product resolution before any embedding; history supplies family context."""

    def __init__(
        self, engine, embedder, *, market, language="en", kinds=None, min_score=0.75
    ):
        self.engine, self.embedder = engine, embedder
        self.market, self.language, self.kinds, self.min_score = (
            market,
            language,
            kinds,
            min_score,
        )

    def search(self, query):
        return self.search_context([query])

    def search_context(self, messages, *, language=None):
        import re

        from app.services.product_catalog import resolve_product

        query = messages[-1]
        if re.search(
            r"\b(stock|availability|reservation|reserve)\b", query, re.IGNORECASE
        ):
            return RetrievalResult(
                [], outcome="human_handoff", reason="unsupported_dynamic_stock"
            )
        with Session(self.engine) as session:
            resolution = resolve_product(session, query, self.market, messages[:-1])
        if resolution.outcome != "resolved":
            return RetrievalResult(
                [], outcome="clarification_required", reason=resolution.reason
            )
        return PgvectorRetriever(
            self.engine,
            self.embedder,
            market=self.market,
            language=language or self.language,
            product_id=resolution.product_id,
            category_id=resolution.category_id,
            variant_id=resolution.variant_id,
            kinds=self.kinds,
            min_score=self.min_score,
            lexical=True,
        ).search(query)
