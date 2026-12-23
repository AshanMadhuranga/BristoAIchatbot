"""Repeatable evaluation-only importing and retirement through existing APIs."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.evaluation.config import check_connection, require_offline
from app.evaluation.environment import engines
from app.evaluation.knowledge import (
    VERSION,
    bundle_digest,
    identifier,
    load_bundle,
    mock_embedder,
    records,
)
from app.models.domain import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgePublication,
    KnowledgeRevision,
    Product,
    ProductAlias,
    ProductVariant,
    StaffUser,
)
from app.services.knowledge_lifecycle import (
    create_revision,
    intact,
    lock_document,
    transition_revision,
)
from app.services.knowledge_retrieval import index_document
from app.services.product_catalog import approve_variant, normalize, variant_eligible

REASON = "FICTIONAL M4.5A offline fixture approval; not real business approval"


def check_marker(session, *, create=False):
    check_connection(session)
    marker = session.get(KnowledgeDocument, identifier("manifest"))
    title = f"FICTIONAL M45A {VERSION} {bundle_digest()}"
    if marker is None and create:
        for model in (Product, ProductVariant, KnowledgeDocument, StaffUser):
            if session.scalar(select(func.count()).select_from(model)):
                raise ValueError(
                    "Refusing import into an unrecognized evaluation dataset"
                )
        marker = KnowledgeDocument(
            id=identifier("manifest"), title=title, is_test_data=True
        )
        session.add(marker)
        session.flush()
    if marker is None or marker.title != title or not marker.is_test_data:
        raise ValueError("Evaluation dataset identity/version mismatch")
    return marker


def import_dataset(settings, *, approve=False):
    require_offline()
    owner, runtime = engines(settings)
    catalogue, knowledge = load_bundle()
    try:
        with Session(owner) as session, session.begin():
            check_connection(session)
            session.execute(text("SELECT pg_advisory_xact_lock(450100)"))
            marker = check_marker(session, create=True)
            if marker.status == "archived":
                raise ValueError(
                    "Retired dataset cannot be silently republished; use a fresh evaluation instance"
                )
            actor = session.get(StaffUser, identifier("reviewer"))
            if actor is None:
                actor = StaffUser(
                    id=identifier("reviewer"),
                    email="m45a@example.invalid",
                    display_name="FICTIONAL offline fixture reviewer",
                    is_test_data=True,
                )
                session.add(actor)
                session.flush()
            expected = {identifier(p["sku"]) for p in catalogue["products"]}
            if set(session.scalars(select(ProductVariant.id))) - expected:
                raise ValueError("Unrecognized evaluation variants; refusing import")
            for item in catalogue["products"]:
                family = item["sku"].split("-")[1]
                parent_id = identifier("family:" + family)
                product = session.get(Product, parent_id)
                if product is None:
                    product = Product(
                        id=parent_id,
                        sku="M45A-FAMILY-" + family,
                        name=item["model"],
                        is_test_data=True,
                    )
                    session.add(product)
                    session.flush()
                if not product.is_test_data or product.name != item["model"]:
                    raise ValueError("Evaluation product differs from versioned source")
                attributes = {
                    "lid": item["lid"],
                    **knowledge["compatibility"].get(item["sku"], {}),
                }
                variant = session.get(ProductVariant, identifier(item["sku"]))
                aliases = {normalize(item["sku"]), normalize(item["model"])}
                if family == "NF":
                    aliases.update(
                        {
                            "nonstick fry pan",
                            "nonstick fry pan ekak",
                            "nonstick thatiya",
                        }
                    )
                if variant is None:
                    variant = ProductVariant(
                        id=identifier(item["sku"]),
                        product_id=parent_id,
                        sku=item["sku"],
                        market="LK",
                        size_cm=item["diameter_cm"],
                        coating=item["coating"],
                        attributes=attributes,
                        is_test_data=True,
                    )
                    session.add(variant)
                    session.flush()
                    session.add_all(
                        ProductAlias(
                            variant_id=variant.id, normalized=a, is_test_data=True
                        )
                        for a in aliases
                    )
                    session.flush()
                elif (
                    not variant.is_test_data
                    or variant.product_id != parent_id
                    or variant.sku != item["sku"]
                    or variant.market != "LK"
                    or float(variant.size_cm) != item["diameter_cm"]
                    or variant.coating != item["coating"]
                    or variant.attributes != attributes
                    or set(
                        session.scalars(
                            select(ProductAlias.normalized).where(
                                ProductAlias.variant_id == variant.id
                            )
                        )
                    )
                    != aliases
                ):
                    raise ValueError("Evaluation variant differs from versioned source")
                if approve:
                    product.status = "approved"
                    session.flush()
                    if variant.status == "draft":
                        approve_variant(session, variant.id, actor.id)
                    elif not variant_eligible(session, variant):
                        raise ValueError(
                            "Previously approved evaluation variant is no longer eligible"
                        )
        if approve:
            # Each record is resumable, while immutable approved manifests stay unchanged.
            ordered = sorted(records(), key=lambda r: r["scenario"] == "expired")
            for record in ordered:
                install_record(owner, record)
            with Session(owner) as session, session.begin():
                marker = check_marker(session)
                if marker.status == "archived":
                    raise ValueError("Dataset was retired during import")
                if marker.status != "approved":
                    approved_at = session.scalar(text("SELECT clock_timestamp()"))
                    marker.status = "approved"
                    marker.approved_by = identifier("reviewer")
                    marker.approved_at = approved_at
        return inspect_dataset(settings)
    finally:
        owner.dispose()
        runtime.dispose()


def create_record_revision(session, doc_id, record):
    now = session.scalar(text("SELECT clock_timestamp()"))
    return create_revision(
        session,
        doc_id,
        identifier("reviewer"),
        contents=[record["content"]],
        kind=record["kind"],
        market="LK",
        language="en",
        valid_from=datetime(2020, 1, 1, tzinfo=UTC),
        valid_until=now + timedelta(seconds=20)
        if record["scenario"] == "expired"
        else None,
        variant_id=identifier(record["sku"]) if record["sku"] else None,
        provenance=f"M45A {VERSION} {bundle_digest()}",
        reason=REASON,
        conflict=record["scenario"] == "conflicting",
        facts=record["facts"],
    )


def expired_unpublished(session, revision):
    """Never renew a published head or an attempt without an expiry deadline."""
    return (
        revision.status == "approved"
        and revision.valid_until is not None
        and session.scalar(
            select(KnowledgePublication.id).where(
                KnowledgePublication.document_id == revision.document_id
            )
        )
        is None
        and revision.valid_until <= session.scalar(text("SELECT clock_timestamp()"))
    )


def prepare_record(owner, record, doc_id):
    with Session(owner) as session, session.begin():
        if check_marker(session).status == "archived":
            raise ValueError("Retired dataset cannot be republished")
        session.execute(text("SELECT pg_advisory_xact_lock(450100)"))
        doc = session.get(KnowledgeDocument, doc_id)
        if doc is None:
            doc = KnowledgeDocument(
                id=doc_id, title="FICTIONAL M45A " + record["key"], is_test_data=True
            )
            session.add(doc)
            session.flush()
            revision = create_record_revision(session, doc_id, record)
        else:
            doc = lock_document(session, doc_id)
            history = session.scalars(
                select(KnowledgeRevision).where(KnowledgeRevision.document_id == doc_id)
            ).all()
            if (
                not doc.is_test_data
                or not history
                or any(
                    not intact(session, item)
                    or item.manifest["contents"] != [record["content"]]
                    or item.manifest.get("facts") != record["facts"]
                    or item.kind != record["kind"]
                    for item in history
                )
            ):
                raise ValueError("Evaluation knowledge differs from versioned source")
            # Chunk positions are allocated monotonically under the document lock;
            # receipt timestamps and random UUIDs do not establish revision order.
            latest = session.scalar(
                select(KnowledgeChunk.revision_id)
                .where(KnowledgeChunk.document_id == doc_id)
                .order_by(KnowledgeChunk.position.desc())
                .limit(1)
            )
            revision = next((item for item in history if item.id == latest), None)
            if revision is None:
                raise ValueError("Evaluation revision history has no current attempt")
            if record["scenario"] == "expired" and expired_unpublished(session, revision):
                # Both transitions commit together. Old manifests/deadlines,
                # approval metadata and review events are never rewritten.
                transition_revision(
                    session, revision.id, identifier("reviewer"), "retired", REASON
                )
                revision = create_record_revision(session, doc_id, record)
        revision_id = revision.id
        if revision.status == "draft":
            transition_revision(
                session, revision_id, identifier("reviewer"), "in_review", REASON
            )
        if record["scenario"] == "conflicting":
            return revision_id, revision.status
        if revision.status == "in_review":
            transition_revision(
                session, revision_id, identifier("reviewer"), "approved", REASON
            )
        return revision_id, revision.status


def publish_record(owner, doc_id, revision_id):
    with Session(owner) as session, session.begin():
        lock_document(session, doc_id)
        revision = session.get(KnowledgeRevision, revision_id, populate_existing=True)
        if expired_unpublished(session, revision):
            return False
        try:
            transition_revision(
                session, revision_id, identifier("reviewer"), "published", REASON
            )
        except ValueError:
            # Expiry can cross while the core publisher acquires catalogue locks.
            # Only that confirmed condition is recoverable; other rejections stop.
            if expired_unpublished(session, revision):
                return False
            raise
        return True


def install_record(owner, record):
    if record["scenario"] == "missing":
        return
    doc_id = identifier("document:" + record["key"])
    for attempt in range(2):
        revision_id, status = prepare_record(owner, record, doc_id)
        if status != "approved":
            break
        index_document(
            owner, doc_id, mock_embedder([record["content"]], kind=record["kind"])
        )
        if publish_record(owner, doc_id, revision_id):
            break
        if attempt == 1:
            raise ValueError(
                "Evaluation revision expired before publication; import remains resumable"
            )
    if record["scenario"] == "withdrawn" and status != "retired":
        with Session(owner) as session, session.begin():
            transition_revision(
                session, revision_id, identifier("reviewer"), "retired", REASON
            )
    if record["scenario"] == "expired":
        with Session(owner) as session:
            deadline = session.get(KnowledgeRevision, revision_id).valid_until
            session.execute(
                text(
                    "SELECT pg_sleep(GREATEST(0, EXTRACT(EPOCH FROM (:deadline-clock_timestamp()))) + 0.02)"
                ),
                {"deadline": deadline},
            )
            assert session.scalar(text("SELECT clock_timestamp()")) > deadline


def inspect_dataset(settings):
    owner, runtime = engines(settings)
    try:
        with Session(owner) as session:
            marker = check_marker(session)
            return {
                "version": VERSION,
                "digest": bundle_digest(),
                "dataset_status": marker.status,
                "approved_at": marker.approved_at.isoformat()
                if marker.approved_at
                else None,
                "variants": session.scalar(
                    select(func.count()).select_from(ProductVariant)
                ),
                "revisions": dict(
                    session.execute(
                        select(KnowledgeRevision.status, func.count()).group_by(
                            KnowledgeRevision.status
                        )
                    ).all()
                ),
                "indexed_chunks": session.scalar(
                    select(func.count())
                    .select_from(KnowledgeChunk)
                    .where(KnowledgeChunk.embedding.is_not(None))
                ),
                "native_review": "pending",
                "embedding": "fixture-embedding-v1",
            }
    finally:
        owner.dispose()
        runtime.dispose()


def cleanup_dataset(settings, confirmation):
    """Retire this version only; preserve immutable facts and review audit."""
    if confirmation != f"bristo_m45_eval:{VERSION}":
        raise ValueError("Exact evaluation dataset confirmation required")
    owner, runtime = engines(settings)
    try:
        with Session(owner) as session, session.begin():
            marker = check_marker(session)
            session.execute(text("SELECT pg_advisory_xact_lock(450100)"))
            for record in records():
                retire_record(session, identifier("document:" + record["key"]))
            for item in load_bundle()[0]["products"]:
                variant = session.get(ProductVariant, identifier(item["sku"]))
                if variant:
                    variant.status = "archived"
            marker.status = "archived"
        return inspect_dataset(settings)
    finally:
        owner.dispose()
        runtime.dispose()


def retire_record(session, doc_id):
    """Retain the full attempt history while retiring every remaining revision."""
    history = session.scalars(
        select(KnowledgeRevision).where(KnowledgeRevision.document_id == doc_id)
    ).all()
    for revision in history:
        if revision.status != "retired":
            transition_revision(
                session, revision.id, identifier("reviewer"), "retired", REASON
            )
