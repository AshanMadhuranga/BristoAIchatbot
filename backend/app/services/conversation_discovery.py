"""Pure discovery proposal plus approved catalogue resolution; caller fences commit."""

import copy
import re
from dataclasses import replace
from itertools import combinations
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.ai import AIProviderError
from app.integrations.conversation import ConversationUnderstanding
from app.models.domain import Product, ProductVariant
from app.services.product_catalog import (
    ProductResolution,
    normalize,
    resolve_product,
    variant_eligible,
)

MESSAGES = {
    "en": {
        "size": "Which size would you like?",
        "product": "Which product or model do you mean?",
        "coating": "Would you prefer nonstick or ceramic coating?",
        "market": "Which market is this question for?",
        "conflict": "Please confirm the product and size you want.",
        "greeting": "Hello! How can I help you choose a product?",
        "closing": "Thank you! Please contact us whenever you need help.",
    },
    "si": {
        "size": "ඔබට අවශ්‍ය ප්‍රමාණය කුමක්ද?",
        "product": "ඔබ අදහස් කරන භාණ්ඩය හෝ මාදිලිය කුමක්ද?",
        "coating": "ඔබට නොඇලෙන හෝ සෙරමික් ආලේපනයක් අවශ්‍යද?",
        "market": "මෙම ප්‍රශ්නය අදාළ වෙළඳපොළ කුමක්ද?",
        "conflict": "අවශ්‍ය භාණ්ඩය සහ ප්‍රමාණය තහවුරු කරන්න.",
        "greeting": "ආයුබෝවන්! භාණ්ඩයක් තෝරා ගැනීමට ඔබට උදව් කරන්නේ කෙසේද?",
        "closing": "ස්තුතියි! උදව් අවශ්‍ය විට නැවත අප අමතන්න.",
    },
    "ta": {
        "size": "உங்களுக்கு எந்த அளவு வேண்டும்?",
        "product": "எந்தப் பொருள் அல்லது மாடலைக் குறிப்பிடுகிறீர்கள்?",
        "coating": "ஒட்டாத பூச்சா அல்லது செராமிக் பூச்சா விரும்புகிறீர்கள்?",
        "market": "இந்தக் கேள்வி எந்த சந்தைக்கானது?",
        "conflict": "தேவையான பொருளையும் அளவையும் உறுதிப்படுத்தவும்.",
        "greeting": "வணக்கம்! ஒரு பொருளைத் தேர்ந்தெடுக்க எப்படி உதவலாம்?",
        "closing": "நன்றி! உதவி தேவைப்படும்போது எங்களைத் தொடர்புகொள்ளுங்கள்.",
    },
    "si-Latn": {
        "size": "Obata awashya pramanaya kumakda?",
        "product": "Oba adahas karana bhandaya ho model eka kumakda?",
        "coating": "Nonstick da ceramic da kamathi?",
        "market": "Me prashnaya adala welandapola kumakda?",
        "conflict": "Awashya bhandaya saha pramanaya thahawuru karanna.",
        "greeting": "Ayubowan! Bhandayak thoraganna kohomada udaw karanne?",
        "closing": "Sthuthiyi! Udaw awashya wita nawatha apawa amathanna.",
    },
}


def conversational_message(kind, language, outcome="clarification_required"):
    base = {"si-en": "si", "ta-en": "ta"}.get(language, language)
    text = MESSAGES.get(base, MESSAGES["en"])[kind]
    if language in {"si-en", "ta-en"}:
        text += "\n" + MESSAGES["en"][kind]
    return {
        "outcome": outcome,
        "language": language,
        "response": text,
        "citations": [],
        "requires_review": True,
    }


def catalogue_context(session, market):
    variants = session.scalars(
        select(ProductVariant)
        .where(ProductVariant.market == market)
        .order_by(ProductVariant.sku)
        .limit(101)
    ).all()
    if len(variants) > 100:
        raise ValueError("Catalogue context exceeds reviewed bound")
    return [
        {
            "sku": v.sku,
            "name": session.get(Product, v.product_id).name,
            "size_cm": str(v.size_cm),
            "coating": v.coating,
        }
        for v in variants
        if variant_eligible(session, v)
    ]


def constrained_candidates(session, identifiers, size, coating):
    """The same structural constraints apply to selection and comparisons."""
    return [
        v
        for identifier in dict.fromkeys(identifiers)
        if (v := session.get(ProductVariant, identifier))
        and (size is None or float(v.size_cm) == float(size))
        and (coating is None or normalize(v.coating) == normalize(coating))
    ]


class ConversationProviderError(AIProviderError):
    def __init__(self, error, language):
        super().__init__(error.code, error.retryable)
        self.response_language = language


def provider_call(operation, language):
    try:
        return operation()
    except AIProviderError as error:
        raise ConversationProviderError(error, language) from None


def usable_sources(sources, information, requirements, requested_predicates):
    from app.services.fact_grounding import requested_coverage, validate_fact

    primary, needed = requested_coverage(
        information, requirements, requested_predicates
    )
    result = []
    for source in sources:
        facts = []
        for value in source.facts:
            try:
                fact = validate_fact(value)
            except (ValueError, TypeError):
                continue
            if fact.predicate in primary | needed and fact.quote in source.content:
                facts.append(fact.model_dump())
        if facts:
            result.append(replace(source, facts=tuple(facts)))
    return result


def covering_sources(
    sources, information, requirements, requested_predicates, subjects
):
    from app.services.fact_grounding import facts_cover_request

    sources = list({s.chunk_id: s for s in sources}.values())
    for count in range(1, min(3, len(sources)) + 1):
        for group in combinations(sources, count):
            if facts_cover_request(
                [f for s in group for f in s.facts],
                information,
                requirements=requirements,
                requested_predicates=requested_predicates,
                subjects=subjects if requirements else (),
                comparison_subjects=subjects if len(subjects) > 1 else (),
            ):
                return list(group)
    return []


def resolve_request(delta, previous):
    """Resolve an omitted delta without conflating it with explicit general."""
    previous = previous or {}
    if (
        delta.action in {"new_topic", "greeting", "closing"}
        or previous.get("phase") == "closed"
    ):
        previous = {}
    if delta.requested_information is not None:
        return delta.requested_information, delta.requested_predicates
    return previous.get("requested_information", "general"), (
        delta.requested_predicates
        if delta.requested_predicates is not None
        else previous.get("requested_predicates")
    )


def propose_discovery(
    engine,
    understanding,
    previous,
    source_id,
    source_hash,
    body,
    generation,
    base_version,
    market,
):
    understanding = ConversationUnderstanding.model_validate(understanding)
    delta = understanding.discovery
    for evidence in delta.evidence:
        if evidence.quote not in body:
            raise ValueError("Preference evidence is not from the source message")
    state = (
        copy.deepcopy(previous)
        if previous and previous.get("ownership_generation") == generation
        else {}
    )
    language_preference = {
        k: state[k]
        for k in ("response_language", "language_explicit", "market")
        if k in state
    }
    information, predicates = resolve_request(delta, state)
    if (
        delta.action in {"switch", "new_topic", "greeting"}
        or state.get("phase") == "closed"
    ):
        # Customer-wide requirements survive a product change. Damage belongs
        # to the previous product; compatibility and budget requirements do not.
        retained = {
            key: copy.deepcopy(value)
            for key, value in state.get("preferences", {}).items()
            if key in {"language", "market", "intended_use", "constraints"}
        }
        if (
            delta.action == "switch"
            and delta.requested_information is None
            and state.get("phase") != "closed"
            and "requested_information" in state.get("preferences", {})
        ):
            retained["requested_information"] = copy.deepcopy(
                state["preferences"]["requested_information"]
            )
        if (
            "constraints" in retained
            and delta.action == "switch"
            and (delta.sku or delta.product_labels)
        ):
            retained["constraints"]["value"] = [
                v for v in retained["constraints"]["value"] if v != "damaged_coating"
            ]
        language_preference["preferences"] = retained
        state = language_preference
    preferences = state.setdefault("preferences", {})
    constraints = delta.constraints
    if constraints is not None:
        current = preferences.get("constraints", {}).get("value", [])
        if delta.constraints_action == "add":
            constraints = list(dict.fromkeys([*current, *constraints]))
        elif delta.constraints_action == "remove":
            constraints = [item for item in current if item not in constraints]
        if constraints == current and "constraints" in preferences:
            constraints = None  # An unchanged snapshot retains its provenance.
    if len(delta.product_labels) > 1:
        for key in ("product", "size", "coating"):
            preferences.pop(key, None)
    if delta.sku:
        # A new exact identity replaces inherited attributes, but explicit
        # contradictory attributes from this same message remain constraints.
        for key in ("size", "coating"):
            preferences.pop(key, None)
    current_language = (
        understanding.explicit_language
        or state.get("response_language")
        or understanding.language
    )
    state.update(
        schema_version=1,
        state_version=base_version + 1,
        source_message_id=str(source_id),
        source_hash=source_hash,
        ownership_generation=generation,
        detected_language=understanding.language,
        response_language=current_language,
        language_explicit=bool(understanding.explicit_language)
        or state.get("language_explicit", False),
        intent=understanding.intent,
        requested_information=information,
        requested_predicates=predicates,
        phase="closed" if delta.action == "closing" else "active",
        market=delta.market or state.get("market") or market,
    )
    if not state["language_explicit"]:
        state["response_language"] = understanding.language
    values = {
        "size": delta.size_cm,
        "coating": delta.coating,
        "intended_use": delta.intended_use,
        "constraints": constraints,
        "market": delta.market,
        "requested_information": delta.requested_information,
        "language": understanding.explicit_language,
        "product": delta.sku
        or (delta.product_labels[0] if len(delta.product_labels) == 1 else None),
    }
    evidence_by_field = {e.field: e for e in delta.evidence}
    market = state["market"]
    for key, value in values.items():
        if value is None:
            continue
        if (
            key in {"requested_information", "language"}
            and preferences.get(key, {}).get("value") == value
        ):
            continue  # An unchanged preference retains its original provenance.
        evidence = evidence_by_field.get(key)
        # Extraction is inferred unless a canonical scalar is literally anchored
        # in the latest customer message. Provider confidence alone never confirms.
        canonical = str(value).removesuffix(".0")
        anchored = (
            bool(
                re.search(
                    r"(?<![\w.])" + re.escape(normalize(canonical)) + r"(?![\w.])",
                    normalize(evidence.quote),
                )
            )
            if evidence
            else False
        )
        confirmed = (
            evidence is not None and key in {"size", "coating", "product"} and anchored
        )
        preferences[key] = {
            "value": value,
            "source_message_id": str(source_id),
            "confidence": evidence.confidence if evidence else understanding.confidence,
            "status": "confirmed" if confirmed else "inferred",
        }
    from app.services.fact_grounding import requested_coverage

    requested_coverage(
        state["requested_information"],
        set(preferences.get("constraints", {}).get("value", []))
        & {"induction_required", "dishwasher_required"},
        state["requested_predicates"],
    )
    if (
        delta.action in {"greeting", "closing", "new_topic"}
        and not delta.product_labels
        and not delta.sku
    ):
        state.update(
            selected_variant_id=None,
            selected_product_id=None,
            product_family_id=None,
            category_id=None,
            candidate_variants=[],
            comparison_variants=[],
            pending_clarification=None,
            product_query=None,
        )
        return state
    product = preferences.get("product", {}).get("value")
    size = preferences.get("size", {}).get("value")
    coating = preferences.get("coating", {}).get("value")
    if (
        not delta.sku
        and not delta.product_labels
        and delta.action in {"refine", "follow_up"}
        and (delta.size_cm or delta.coating)
        and previous
        and previous.get("selected_variant_id")
    ):
        with Session(engine) as session:
            old = session.get(ProductVariant, UUID(previous["selected_variant_id"]))
            if old:
                product = session.get(Product, old.product_id).name
                origin = preferences.get("product", {}).get(
                    "source_message_id", previous["source_message_id"]
                )
                preferences["product"] = {
                    "value": product,
                    "status": "inferred",
                    "confidence": understanding.confidence,
                    "derived_from_source_message_id": origin,
                    "source_message_id": str(source_id),
                    "derived_from_variant": str(old.id),
                }
                if delta.coating and normalize(delta.coating) != normalize(old.coating):
                    # Coating corrections may cross approved sibling families;
                    # match the same canonical family stem, never arbitrary NLP.
                    stem = (
                        normalize(product).replace(normalize(old.coating), "").strip()
                    )
                    siblings = [
                        session.get(Product, v.product_id).name
                        for v in session.scalars(
                            select(ProductVariant).where(
                                ProductVariant.market == market
                            )
                        )
                        if variant_eligible(session, v)
                        and normalize(v.coating) == normalize(delta.coating)
                        and normalize(session.get(Product, v.product_id).name)
                        .replace(normalize(v.coating), "")
                        .strip()
                        == stem
                    ]
                    if len(set(siblings)) == 1:
                        product = siblings[0]
                        preferences["product"]["value"] = product
    # Identity resolution uses approved labels; constraints are never mixed into
    # free text where the lexical resolver could silently ignore an unknown coat.
    query = str(product) if product else ""
    with Session(engine) as session:
        if (
            previous
            and previous.get("comparison_variants")
            and delta.action in {"follow_up", "refine"}
            and state["requested_information"]
            in {
                "comparison",
                "specifications",
                "price",
                "warranty",
                "returns",
                "delivery",
                "care",
            }
            and not delta.sku
            and not delta.product_labels
            and delta.size_cm is None
            and delta.coating is None
        ):
            candidates = constrained_candidates(
                session,
                [UUID(v) for v in previous["comparison_variants"]],
                size,
                coating,
            )
            candidates = [
                v
                for v in candidates
                if v.market == market and variant_eligible(session, v)
            ]
            comparison = [str(v.id) for v in candidates]
            state.update(
                selected_variant_id=None,
                selected_product_id=None,
                product_family_id=None,
                category_id=None,
                candidate_variants=comparison,
                comparison_variants=comparison if len(comparison) == 2 else [],
                pending_clarification=None if len(comparison) == 2 else "product",
                product_query=None,
            )
            return state
        if len(delta.product_labels) > 1:
            matches = [
                resolve_product(session, label, market)
                for label in delta.product_labels
            ]
            comparison = [
                match.variant_id for match in matches if match.outcome == "resolved"
            ]
            candidates = constrained_candidates(session, comparison, size, coating)
            conflict = len(candidates) != len(set(comparison))
            comparison = [str(v.id) for v in candidates]
            complete = (
                state["requested_information"] == "comparison"
                and len(set(comparison)) == 2
                and not conflict
            )
            state.update(
                selected_variant_id=None,
                selected_product_id=None,
                product_family_id=None,
                category_id=None,
                candidate_variants=comparison,
                comparison_variants=comparison if complete else [],
                pending_clarification=None
                if complete
                else "conflict"
                if conflict
                else "product",
                product_query=None,
            )
            return state
        resolution = resolve_product(session, query, market) if query else None
        if (
            resolution is None
            and previous
            and previous.get("candidate_variants")
            and delta.action in {"refine", "follow_up"}
            and not delta.sku
            and not delta.product_labels
        ):
            resolution = ProductResolution(
                None,
                None,
                None,
                "clarification_required",
                "retained_candidates",
                tuple(UUID(v) for v in previous["candidate_variants"]),
            )
        if resolution:
            pool = list(resolution.candidate_ids)
            # Size/coating refinements may select another sibling of a previously
            # resolved variant. The product label was changed to its family above.
            candidates = constrained_candidates(session, pool, size, coating)
            if len(candidates) == 1:
                variant = candidates[0]
                parent = session.get(Product, variant.product_id)
                resolution = ProductResolution(
                    variant.id,
                    parent.id,
                    parent.category_id,
                    "resolved",
                    "structured_constraints",
                    (variant.id,),
                )
            else:
                resolution = ProductResolution(
                    None,
                    None,
                    None,
                    "clarification_required",
                    "constraint_conflict",
                    tuple(v.id for v in candidates),
                )
        if (
            resolution
            and previous
            and not previous.get("selected_variant_id")
            and previous.get("candidate_variants")
            and delta.action in {"refine", "follow_up"}
            and not delta.sku
            and not delta.product_labels
        ):
            allowed = set(previous["candidate_variants"])
            kept = tuple(v for v in resolution.candidate_ids if str(v) in allowed)
            if kept != resolution.candidate_ids:
                resolution = replace(
                    resolution,
                    variant_id=None,
                    product_id=None,
                    category_id=None,
                    outcome="clarification_required",
                    candidate_ids=kept,
                )
        candidates = list(resolution.candidate_ids) if resolution else []
        if len(candidates) > 20:
            candidates = []
        variants = [session.get(ProductVariant, v) for v in candidates]
        families = {v.product_id for v in variants}
        state["product_family_id"] = (
            str(next(iter(families))) if len(families) == 1 else None
        )
        if resolution and resolution.outcome == "resolved":
            state.update(
                selected_variant_id=str(resolution.variant_id),
                selected_product_id=str(resolution.product_id),
                category_id=str(resolution.category_id)
                if resolution.category_id
                else None,
                pending_clarification=None,
            )
        else:
            missing = (
                "market"
                if not catalogue_context(session, market)
                else "product"
                if not candidates or len(families) > 1
                else "size"
                if not size
                else "coating"
                if not coating
                else "conflict"
            )
            state.update(
                selected_variant_id=None,
                selected_product_id=None,
                category_id=None,
                pending_clarification=missing,
            )
        state["candidate_variants"] = [str(v) for v in candidates]
        state["product_query"] = query or None
        state["comparison_variants"] = []
    return state


def state_variants(state):
    return {UUID(v) for v in state.get("candidate_variants", [])} if state else set()


def execute_turn(
    engine,
    provider,
    retriever,
    context,
    preferred,
    previous,
    source_id,
    source_hash,
    generation,
    base_version,
    market,
):
    """One branch of existing orchestration, not a separate processing engine."""
    from dataclasses import asdict

    from app.integrations.ai import AIProviderError
    from app.services.ai_orchestration import fallback
    from app.services.fact_grounding import grounded_conversation_answer
    from app.services.knowledge_retrieval import PgvectorRetriever

    if previous and previous.get("ownership_generation") != generation:
        previous = None
    if not previous and preferred in {"en", "si", "ta", "si-en", "ta-en", "si-Latn"}:
        previous = {
            "ownership_generation": generation,
            "response_language": preferred,
            "language_explicit": True,
            "language_origin": "customer_profile",
        }
    with Session(engine) as session:
        catalogue = catalogue_context(session, market)
    if not getattr(provider, "supports_discovery", False):
        raise ValueError("Conversation-aware provider contract required")
    analysis = provider.analyze(
        context, preferred, discovery=copy.deepcopy(previous), catalogue=catalogue
    )
    understanding = ConversationUnderstanding.model_validate(analysis.value)
    language = (
        understanding.explicit_language
        or (previous or {}).get("response_language")
        or preferred
        or understanding.language
    )
    usage = {"analysis": asdict(analysis.usage)}
    if understanding.confidence < 0.7 or understanding.language == "unknown":
        return fallback("clarification_required", language), None, usage, None
    state = propose_discovery(
        engine,
        understanding,
        previous,
        source_id,
        source_hash,
        context[-1].text,
        generation,
        base_version,
        market,
    )
    language = state["response_language"]
    market = state["market"]
    # Never persist exact source spans; provenance uses message IDs and confidence.
    metadata = {
        "schema_version": 2,
        **understanding.model_dump(exclude={"discovery": {"evidence"}}),
        "discovery_state": state,
    }
    action, information = understanding.discovery.action, state["requested_information"]
    if understanding.intent in {
        "availability",
        "order",
        "refund",
        "complaint",
        "sensitive",
        "unsupported",
    } or set(state["preferences"].get("constraints", {}).get("value", [])) & {
        "damaged_coating",
    }:
        return fallback("human_handoff", language), state, usage, metadata
    if action in {"greeting", "closing"}:
        return (
            conversational_message(action, language, "answer"),
            state,
            usage,
            metadata,
        )
    if state["pending_clarification"] and information != "cooking":
        return (
            conversational_message(state["pending_clarification"], language),
            state,
            usage,
            metadata,
        )
    if not hasattr(retriever, "embedder"):
        outcome = (
            "human_handoff"
            if set(state["preferences"].get("constraints", {}).get("value", []))
            & {"induction_required", "dishwasher_required"}
            else "insufficient_knowledge"
        )
        return fallback(outcome, language), state, usage, metadata
    kinds = {
        "specifications": {"product"},
        "price": {"product"},
        "comparison": {"product"},
        "warranty": {"warranty"},
        "returns": {"returns"},
        "delivery": {"delivery"},
        "care": {"care", "instructions"},
        "cooking": {"cooking"},
    }.get(information, {"product"})
    requirements = set(state["preferences"].get("constraints", {}).get("value", [])) & {
        "induction_required",
        "dishwasher_required",
    }
    if requirements:
        if information == "cooking":
            # General guidance cannot establish a particular product's suitability.
            return fallback("human_handoff", language), state, usage, metadata
        if state.get("comparison_variants") or not state.get("selected_variant_id"):
            return fallback("human_handoff", language), state, usage, metadata
        kinds = kinds | {"product", "instructions"}
    selected = state.get("comparison_variants") or (
        [state["selected_variant_id"]] if state["selected_variant_id"] else [None]
    )
    sources, subjects = [], set()
    for key in selected[:2]:
        with Session(engine) as session:
            variant = session.get(ProductVariant, UUID(key)) if key else None
            product = session.get(Product, variant.product_id) if variant else None
            selection = {
                "product_id": product.id if product else None,
                "variant_id": variant.id if variant else None,
                "category_id": product.category_id if product else None,
            }
            if variant:
                subjects.add(variant.sku)
        # General cooking is deliberately separate from product safety evidence.
        if information == "cooking":
            selection = {}
        for source_language in dict.fromkeys([language, "en"]):
            searcher = PgvectorRetriever(
                engine,
                retriever.embedder,
                market=market,
                language=source_language,
                kinds=kinds,
                lexical=True,
                observer=getattr(retriever, "observer", None),
                **selection,
            )
            found = provider_call(
                lambda searcher=searcher: searcher.search(context[-1].text), language
            )
            part = asdict(found.usage)
            total = usage.setdefault("embedding", {})
            for name, value in part.items():
                total[name] = (
                    (total.get(name) or 0) + value
                    if value is not None
                    else total.get(name)
                )
            sources.extend(
                usable_sources(
                    found.sources,
                    information,
                    requirements,
                    state["requested_predicates"],
                )
            )
            if covering_sources(
                sources,
                information,
                requirements,
                state["requested_predicates"],
                subjects,
            ):
                break
    sources = covering_sources(
        sources, information, requirements, state["requested_predicates"], subjects
    )
    if not sources:
        outcome = "human_handoff" if requirements else "insufficient_knowledge"
        return fallback(outcome, language), state, usage, metadata
    validation_sources = copy.deepcopy(sources)
    required_predicates = {
        "induction_required": "induction_compatible",
        "dishwasher_required": "dishwasher_safe",
    }
    if any(
        not any(
            f.get("predicate") == required_predicates[r] and f.get("value") == "true"
            for s in validation_sources
            for f in s.facts
        )
        for r in requirements
    ):
        return fallback("human_handoff", language), state, usage, metadata
    composed = provider_call(
        lambda: provider.compose(
            context, language, sources, discovery=copy.deepcopy(state)
        ),
        language,
    )
    usage["generation"] = asdict(composed.usage)
    try:
        result = grounded_conversation_answer(
            composed.value,
            language,
            validation_sources,
            information,
            requirements=requirements,
            subjects=subjects if requirements else (),
            requested_predicates=state["requested_predicates"],
            comparison_subjects=subjects if len(subjects) > 1 else (),
        )
    except (AIProviderError, ValueError, TypeError):
        result = fallback("human_handoff", language)
    return result, state, usage, metadata
