"""Exact product identity and conservative lexical constraints; no language detection."""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select

from app.models.domain import Product, ProductAlias, ProductVariant, StaffUser
from app.services.knowledge_lifecycle import catalogue_lock, digest


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def variant_manifest(session, variant):
    aliases = session.scalars(
        select(ProductAlias.normalized)
        .where(ProductAlias.variant_id == variant.id)
        .order_by(ProductAlias.normalized)
    ).all()
    return {
        "product_id": str(variant.product_id),
        "sku": variant.sku,
        "market": variant.market,
        "size_cm": str(Decimal(variant.size_cm).quantize(Decimal(".01"))),
        "coating": variant.coating,
        "attributes": variant.attributes,
        "aliases": aliases,
    }


def variant_eligible(session, variant, *, lock=False):
    if variant is None:
        return False
    if lock:
        catalogue_lock(session, variant.id)
        variant = session.get(ProductVariant, variant.id, populate_existing=True)
    product = (
        session.get(Product, variant.product_id, populate_existing=True)
        if variant
        else None
    )
    return bool(
        variant
        and product
        and product.status == "approved"
        and variant.status == "approved"
        and not variant.conflicted
        and variant.approved_by
        and variant.approved_at
        and variant.approved_hash == digest(variant_manifest(session, variant))
    )


def approve_variant(session, variant_id, actor):
    variant = session.get(ProductVariant, variant_id, with_for_update=True)
    if (
        not variant
        or variant.status != "draft"
        or session.get(StaffUser, actor) is None
        or variant.conflicted
    ):
        raise ValueError("Draft variant and reviewer required")
    manifest_hash = digest(variant_manifest(session, variant))
    approved_at = session.scalar(select(func.clock_timestamp()))
    variant.approved_hash = manifest_hash
    variant.approved_by = actor
    variant.approved_at = approved_at
    variant.status = "approved"
    session.flush()
    return variant


@dataclass(frozen=True)
class ProductResolution:
    variant_id: object | None
    product_id: object | None
    category_id: object | None
    outcome: str
    reason: str
    candidate_ids: tuple = ()


def _contains(text, phrase):
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text) is not None


FOLLOW_UP_WORDS = {
    "actually",
    "instead",
    "rather",
    "no",
    "yes",
    "please",
    "the",
    "a",
    "an",
    "and",
    "or",
    "what",
    "about",
    "is",
    "are",
    "its",
    "it",
    "this",
    "that",
    "one",
    "ones",
    "size",
    "coating",
    "warranty",
    "care",
    "cleaning",
    "clean",
    "delivery",
    "returns",
    "instructions",
    "how",
    "to",
    "use",
    "wash",
    "tell",
    "me",
    "more",
    "same",
    "cm",
    "eka",
    "ekak",
}


def recognized_follow_up(value, coatings):
    """Small, explicit grammar for elliptical turns; unknown words fail closed.

    This is not language detection. Other languages need approved identity aliases
    or clarification rather than silently inheriting the last product.
    """
    remainder = re.sub(r"(?<!\w)\d+(?:\.\d+)?\s*cm\b", " ", value)
    for coating in sorted(coatings, key=len, reverse=True):
        remainder = re.sub(r"(?<!\w)" + re.escape(coating) + r"(?!\w)", " ", remainder)
    words = re.findall(r"\w+", remainder)
    return bool(re.search(r"\w", value)) and all(
        word in FOLLOW_UP_WORDS for word in words
    )


def resolve_product(session, query, market, history=()):
    variants = session.scalars(
        select(ProductVariant).where(ProductVariant.market == market)
    ).all()
    usable = [v for v in variants if variant_eligible(session, v)]
    all_skus = session.scalars(select(ProductVariant.sku)).all()
    aliases = session.execute(
        select(ProductAlias.variant_id, ProductAlias.normalized)
    ).all()
    names = [
        (p.id, normalize(value))
        for p in session.scalars(select(Product)).all()
        for value in (p.name, p.sku)
    ]
    known_coatings = {normalize(v.coating) for v in usable}
    scope, sizes, coatings, candidates = [], set(), set(), []
    reason = "ambiguous_or_unverified_variant"
    # Replay only caller-bounded chronological user context. Ambiguous candidates
    # are constraints, never selected variants or durable conversation state.
    for turn in (*history, query):
        value = normalize(turn)
        specified = [
            sku
            for sku in all_skus
            if re.search(
                r"(?<![\w-])" + re.escape(normalize(sku)) + r"(?![\w-])", value
            )
        ]
        unknown_skus = [
            token
            for token in re.findall(
                r"(?<![\w-])[a-z0-9]+(?:[-_][a-z0-9]+)+(?![\w-])", value
            )
            if any(c.isdigit() for c in token) and any(c.isalpha() for c in token)
        ]
        next_sizes = {
            Decimal(s) for s in re.findall(r"(?<!\w)(\d+(?:\.\d+)?)\s*cm\b", value)
        }
        next_coatings = {c for c in known_coatings if _contains(value, c)}
        if len(specified) > 1 or any(
            token not in {normalize(s) for s in all_skus} for token in unknown_skus
        ):
            scope, candidates = [], []
            reason = "conflicting_or_unknown_sku"
            continue
        if specified:
            candidates = [v for v in usable if v.sku in specified]
            candidates = [
                v
                for v in candidates
                if (not next_sizes or v.size_cm in next_sizes)
                and (not next_coatings or normalize(v.coating) in next_coatings)
            ]
            scope = candidates
            sizes = {v.size_cm for v in candidates}
            coatings = {normalize(v.coating) for v in candidates}
            continue
        ids = {identifier for identifier, alias in aliases if _contains(value, alias)}
        matches = [
            (identifier, name) for identifier, name in names if _contains(value, name)
        ]
        if matches:
            longest = max(len(name) for _, name in matches)
            matched_families = {
                identifier for identifier, name in matches if len(name) == longest
            }
            ids.update(v.id for v in usable if v.product_id in matched_families)
        if ids or matches:
            sizes, coatings = next_sizes, next_coatings
            # Aliases retain their actual candidate set even without "cm".
            scope = [v for v in usable if v.id in ids]
            sizes = sizes or {v.size_cm for v in scope}
            coatings = coatings or {normalize(v.coating) for v in scope}
        elif scope and recognized_follow_up(value, known_coatings):
            if len(candidates) == 1 and (next_sizes or next_coatings):
                # A correction to a selected variant can replace its size; an
                # ambiguous alias is refined strictly within its original set.
                scope = [v for v in usable if v.product_id == candidates[0].product_id]
            sizes, coatings = next_sizes or sizes, next_coatings or coatings
        else:
            # An unresolved explicit product reference breaks inheritance. Do not
            # search further back and resurrect an earlier, unrelated selection.
            scope, candidates = [], []
            continue
        candidates = [
            v
            for v in scope
            if (not sizes or v.size_cm in sizes)
            and (not coatings or normalize(v.coating) in coatings)
        ]
    if len(candidates) != 1:
        return ProductResolution(
            None,
            None,
            None,
            "clarification_required",
            reason,
            tuple(v.id for v in candidates),
        )
    variant = candidates[0]
    product = session.get(Product, variant.product_id)
    return ProductResolution(
        variant.id,
        product.id,
        product.category_id,
        "resolved",
        "verified_variant",
        (variant.id,),
    )
