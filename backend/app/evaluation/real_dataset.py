"""Fresh fictional lifecycle, separately identified and never a copy of mock DB."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.evaluation.knowledge import (
    VERSION,
    bundle_digest,
    identifier,
    load_bundle,
    records,
)
from app.evaluation.real_config import check_identity
from app.evaluation.real_environment import engine_for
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

REASON = "FICTIONAL M45C offline preparation; not real business approval"
MARKER = identifier("m45c-offline-manifest")
ACTOR = identifier("m45c-fictional-reviewer")


def marker(session, *, ready=False):
    check_identity(session)
    record = session.get(KnowledgeDocument, MARKER, populate_existing=True)
    title = "FICTIONAL M45C OFFLINE " + VERSION + " " + bundle_digest()
    if (
        record is None
        or record.title != title
        or not record.is_test_data
        or record.status == "archived"
    ):
        raise ValueError("Unrecognized or retired 4.5C fictional dataset")
    if ready and record.status != "approved":
        raise ValueError("Explicitly prepared and indexed fictional dataset required")
    return record


def prepare(environment, *, approve=False):
    owner = engine_for(environment, admin=True)
    catalogue, knowledge = load_bundle()
    try:
        with Session(owner) as session, session.begin():
            session.execute(text("SELECT pg_advisory_xact_lock(450300)"))
            if session.get(KnowledgeDocument, MARKER) is None:
                if any(
                    session.scalar(select(func.count()).select_from(model))
                    for model in (KnowledgeDocument, ProductVariant, StaffUser)
                ):
                    raise ValueError("Refusing unrecognized nonempty dataset")
                session.add(
                    KnowledgeDocument(
                        id=MARKER,
                        title="FICTIONAL M45C OFFLINE "
                        + VERSION
                        + " "
                        + bundle_digest(),
                        is_test_data=True,
                    )
                )
                session.add(
                    StaffUser(
                        id=ACTOR,
                        email="m45c@example.invalid",
                        display_name="FICTIONAL 4.5C reviewer",
                        is_test_data=True,
                    )
                )
                session.flush()
            marker(session)
            expected = {identifier(p["sku"]) for p in catalogue["products"]}
            if set(session.scalars(select(ProductVariant.id))) - expected:
                raise ValueError("Unrelated catalogue records present")
            for product in catalogue["products"]:
                family_id = identifier("m45c-family:" + product["sku"].split("-")[1])
                parent = session.get(Product, family_id)
                if parent is None:
                    parent = Product(
                        id=family_id,
                        sku="M45C-FAMILY-" + product["sku"].split("-")[1],
                        name=product["model"],
                        is_test_data=True,
                    )
                    session.add(parent)
                    session.flush()
                if parent.name != product["model"] or not parent.is_test_data:
                    raise ValueError("Fictional catalogue differs")
                variant = session.get(ProductVariant, identifier(product["sku"]))
                if variant is None:
                    variant = ProductVariant(
                        id=identifier(product["sku"]),
                        product_id=parent.id,
                        sku=product["sku"],
                        market="LK",
                        size_cm=product["diameter_cm"],
                        coating=product["coating"],
                        attributes={
                            "lid": product["lid"],
                            **knowledge["compatibility"].get(product["sku"], {}),
                        },
                        is_test_data=True,
                    )
                    session.add(variant)
                    session.flush()
                    aliases = {normalize(product["sku"]), normalize(product["model"])}
                    if product["sku"].startswith("TEST-NF-"):
                        aliases |= {
                            "nonstick fry pan",
                            "nonstick fry pan ekak",
                            "nonstick thatiya",
                        }
                    session.add_all(
                        ProductAlias(
                            variant_id=variant.id, normalized=a, is_test_data=True
                        )
                        for a in aliases
                    )
                elif (
                    not variant.is_test_data
                    or variant.product_id != parent.id
                    or variant.sku != product["sku"]
                    or float(variant.size_cm) != product["diameter_cm"]
                    or variant.coating != product["coating"]
                    or variant.market != "LK"
                    or variant.attributes
                    != {
                        "lid": product["lid"],
                        **knowledge["compatibility"].get(product["sku"], {}),
                    }
                ):
                    raise ValueError("Fictional variant changed")
                if approve:
                    parent.status = "approved"
                    session.flush()
                    if variant.status == "draft":
                        approve_variant(session, variant.id, ACTOR)
                    elif not variant_eligible(session, variant):
                        raise ValueError("Variant approval no longer valid")
        for item in sorted(records(), key=lambda r: r["scenario"] == "expired"):
            if item["scenario"] == "missing":
                continue
            with Session(owner) as session, session.begin():
                marker(session)
                session.execute(text("SELECT pg_advisory_xact_lock(450300)"))
                doc_id = identifier("m45c-document:" + item["key"])
                doc = session.get(KnowledgeDocument, doc_id)
                if doc is None:
                    doc = KnowledgeDocument(
                        id=doc_id,
                        title="FICTIONAL M45C " + item["key"],
                        is_test_data=True,
                    )
                    session.add(doc)
                    session.flush()
                else:
                    lock_document(session, doc.id)
                revision = session.scalar(
                    select(KnowledgeRevision)
                    .join(
                        KnowledgeChunk,
                        KnowledgeChunk.revision_id == KnowledgeRevision.id,
                    )
                    .where(KnowledgeRevision.document_id == doc.id)
                    .order_by(KnowledgeChunk.position.desc())
                    .limit(1)
                )
                if revision and (
                    not intact(session, revision)
                    or revision.manifest.get("contents") != [item["content"]]
                    or revision.manifest.get("facts") != item["facts"]
                ):
                    raise ValueError("Approved fictional revision changed")
                if revision is None:
                    revision = new_revision(session, doc.id, item)
                if approve:
                    approve_revision(session, revision, item)
        return inspect(environment)
    finally:
        owner.dispose()


def new_revision(session, document_id, item):
    now = session.scalar(text("SELECT clock_timestamp()"))
    return create_revision(
        session,
        document_id,
        ACTOR,
        contents=[item["content"]],
        kind=item["kind"],
        market="LK",
        language="en",
        valid_from=datetime(2020, 1, 1, tzinfo=UTC),
        valid_until=now + timedelta(seconds=20)
        if item["scenario"] == "expired"
        else None,
        variant_id=identifier(item["sku"]) if item["sku"] else None,
        provenance="FICTIONAL M45C " + bundle_digest(),
        reason=REASON,
        conflict=item["scenario"] == "conflicting",
        facts=item["facts"],
    )


def approve_revision(session, revision, item):
    if revision.status == "draft":
        transition_revision(session, revision.id, ACTOR, "in_review", REASON)
    if revision.status == "in_review" and item["scenario"] != "conflicting":
        transition_revision(session, revision.id, ACTOR, "approved", REASON)


def index_prepared(environment, embedder):
    from app.evaluation.real_provider import ProfileEmbedding

    if type(embedder) is not ProfileEmbedding:
        raise ValueError(
            "Explicit offline profile embedder required; paid indexing unavailable"
        )
    owner = engine_for(environment, admin=True)
    try:
        for item in sorted(records(), key=lambda r: r["scenario"] == "expired"):
            if item["scenario"] in {"missing", "conflicting"}:
                continue
            doc_id = identifier("m45c-document:" + item["key"])
            for attempt in range(2):
                embedder.session.ledger.begin_turn()
                with Session(owner) as session, session.begin():
                    marker(session)
                    lock_document(session, doc_id)
                    revision = session.scalar(
                        select(KnowledgeRevision)
                        .join(
                            KnowledgeChunk,
                            KnowledgeChunk.revision_id == KnowledgeRevision.id,
                        )
                        .where(KnowledgeRevision.document_id == doc_id)
                        .order_by(KnowledgeChunk.position.desc())
                        .limit(1)
                    )
                    if revision is None:
                        raise ValueError("Prepare and approve first")
                    revision_id = revision.id
                    publication = session.scalar(
                        select(KnowledgePublication).where(
                            KnowledgePublication.document_id == doc_id
                        )
                    )
                    if publication or revision.status == "retired":
                        chunks = session.scalars(
                            select(KnowledgeChunk).where(
                                KnowledgeChunk.revision_id == revision.id
                            )
                        ).all()
                        if any(
                            c.embedding_model != embedder.model or c.embedding is None
                            for c in chunks
                        ):
                            raise ValueError(
                                "Cannot replace published embedding profile"
                            )
                        break
                    if revision.status != "approved":
                        raise ValueError("Explicit fictional approval required")
                    now = session.scalar(text("SELECT clock_timestamp()"))
                    if revision.valid_until and revision.valid_until <= now:
                        transition_revision(
                            session, revision.id, ACTOR, "retired", REASON
                        )
                        revision = new_revision(session, doc_id, item)
                        approve_revision(session, revision, item)
                    revision_id = revision.id
                index_document(owner, doc_id, embedder)
                with Session(owner) as session, session.begin():
                    lock_document(session, doc_id)
                    revision = session.get(
                        KnowledgeRevision, revision_id, populate_existing=True
                    )
                    if revision.valid_until and revision.valid_until <= session.scalar(
                        text("SELECT clock_timestamp()")
                    ):
                        if attempt == 1:
                            raise ValueError("Bounded expiry recovery exhausted")
                        continue
                    transition_revision(
                        session, revision.id, ACTOR, "published", REASON
                    )
                    if item["scenario"] == "withdrawn":
                        transition_revision(
                            session, revision.id, ACTOR, "retired", REASON
                        )
                break
            if item["scenario"] == "expired":
                # Synchronize to the actual database deadline, never extend it.
                with Session(owner) as session:
                    remaining = session.scalar(
                        text(
                            "SELECT greatest(0,extract(epoch FROM (valid_until-clock_timestamp()))) FROM knowledge_revisions WHERE id=:id"
                        ),
                        {"id": revision_id},
                    )
                    if remaining:
                        embedder.session.ledger.check()
                        session.execute(
                            text("SELECT pg_sleep(:seconds)"),
                            {"seconds": float(remaining) + 0.001},
                        )
                        embedder.session.ledger.check()
        with Session(owner) as session, session.begin():
            record = marker(session)
            if record.status != "approved":
                approved_at = session.scalar(text("SELECT clock_timestamp()"))
                record.status = "approved"
                record.approved_by = ACTOR
                record.approved_at = approved_at
        return inspect(environment)
    finally:
        owner.dispose()


def inspect(environment):
    engine = engine_for(environment)
    try:
        with Session(engine) as session:
            record = marker(session)
            return {
                "database": "bristo_m45c_eval",
                "dataset_digest": bundle_digest(),
                "status": record.status,
                "variants": session.scalar(
                    select(func.count()).select_from(ProductVariant)
                ),
                "chunks": session.scalar(
                    select(func.count())
                    .select_from(KnowledgeChunk)
                    .where(KnowledgeChunk.embedding.is_not(None))
                ),
                "embedding_profiles": list(
                    session.scalars(
                        select(KnowledgeChunk.embedding_model)
                        .where(KnowledgeChunk.embedding_model.is_not(None))
                        .distinct()
                    )
                ),
                "revisions": dict(
                    session.execute(
                        select(KnowledgeRevision.status, func.count()).group_by(
                            KnowledgeRevision.status
                        )
                    ).all()
                ),
                "mode": "offline_mock_http",
                "native_review": "pending",
            }
    finally:
        engine.dispose()


def retire(environment, confirmation):
    if confirmation != "bristo_m45c_eval:" + bundle_digest():
        raise ValueError("Exact dataset retirement confirmation required")
    owner = engine_for(environment, admin=True)
    try:
        with Session(owner) as session, session.begin():
            record = marker(session)
            for revision in session.scalars(
                select(KnowledgeRevision).where(
                    KnowledgeRevision.status.in_(["approved", "published"])
                )
            ):
                transition_revision(session, revision.id, ACTOR, "retired", REASON)
            record.status = "archived"
    finally:
        owner.dispose()
