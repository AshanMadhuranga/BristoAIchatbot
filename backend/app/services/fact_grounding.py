"""Approved canonical facts and trusted multilingual rendering, never model prose."""

import re
from decimal import Decimal, InvalidOperation

from app.integrations.ai import AIProviderError
from app.integrations.conversation import ApprovedFact, ConversationDraft

CONDITIONS = {
    "en": {
        "manufacturing_defects_only": "Manufacturing defects only.",
        "proof_of_purchase_required": "Proof of purchase is required.",
        "wear_excluded": "Wear is not covered.",
        "accidental_damage_excluded": "Accidental damage is not covered.",
        "unused_and_packaged": "The product must be unused and in its original packaging.",
        "staff_assessment_required": "Staff assessment is required; approval is not guaranteed.",
    },
    "si": {
        "manufacturing_defects_only": "නිෂ්පාදන දෝෂ සඳහා පමණි.",
        "proof_of_purchase_required": "මිලදී ගැනීමේ සාක්ෂිය අවශ්‍යයි.",
        "wear_excluded": "භාවිතයෙන් ඇතිවන ගෙවීම් ආවරණය නොවේ.",
        "accidental_damage_excluded": "හදිසි අනතුරු හානි ආවරණය නොවේ.",
        "unused_and_packaged": "භාණ්ඩය භාවිත නොකළ සහ මුල් ඇසුරුමේ තිබිය යුතුයි.",
        "staff_assessment_required": "කාර්ය මණ්ඩල පරීක්ෂාව අවශ්‍යයි; අනුමැතිය සහතික නොවේ.",
    },
    "ta": {
        "manufacturing_defects_only": "உற்பத்திக் குறைபாடுகளுக்கு மட்டும்.",
        "proof_of_purchase_required": "வாங்கியதற்கான ஆதாரம் தேவை.",
        "wear_excluded": "பயன்பாட்டுத் தேய்மானம் உள்ளடங்காது.",
        "accidental_damage_excluded": "விபத்துச் சேதம் உள்ளடங்காது.",
        "unused_and_packaged": "பொருள் பயன்படுத்தப்படாமல் அசல் பொதியில் இருக்க வேண்டும்.",
        "staff_assessment_required": "பணியாளர் மதிப்பீடு தேவை; ஒப்புதல் உறுதியில்லை.",
    },
    "si-Latn": {
        "manufacturing_defects_only": "Nishpadana dosha sandaha pamanai.",
        "proof_of_purchase_required": "Miladi ganeeme sakshi awashyai.",
        "wear_excluded": "Bhavithayen athiwana geweem awaranaya nowe.",
        "accidental_damage_excluded": "Hadisi anathuru hani awaranaya nowe.",
        "unused_and_packaged": "Bhandaya bhavitha nokala saha mul asurume thibiya yuthui.",
        "staff_assessment_required": "Karya mandala parikshawa awashyai; anumathiya sahathika nowe.",
    },
}

TEMPLATES = {
    "en": {
        "size_cm": "Size: {value} cm.",
        "coating": "Coating: {value}.",
        "warranty_months": "Warranty period: {value} months.",
        "price": "Approved price: {value} LKR.",
        "returns_days": "Return-review window: {value} days.",
        "delivery_available": "Direct delivery is {value}.",
        "care": "{value}",
        "cooking": "{value}",
    },
    "si": {
        "size_cm": "ප්‍රමාණය: {value} cm.",
        "coating": "ආලේපනය: {value}.",
        "warranty_months": "වගකීම් කාලය: මාස {value}.",
        "price": "අනුමත මිල: {value} LKR.",
        "returns_days": "ආපසු භාරදීම සලකා බැලීමේ කාලය: දින {value}.",
        "delivery_available": "සෘජු බෙදාහැරීම {value}.",
        "care": "{value}",
        "cooking": "{value}",
    },
    "ta": {
        "size_cm": "அளவு: {value} cm.",
        "coating": "பூச்சு: {value}.",
        "warranty_months": "உத்தரவாதக் காலம்: {value} மாதங்கள்.",
        "price": "அங்கீகரிக்கப்பட்ட விலை: {value} LKR.",
        "returns_days": "திரும்பப் பெறும் மதிப்பாய்வுக் காலம்: {value} நாட்கள்.",
        "delivery_available": "நேரடி விநியோகம் {value}.",
        "care": "{value}",
        "cooking": "{value}",
    },
    "si-Latn": {
        "size_cm": "Pramanaya: {value} cm.",
        "coating": "Aalepanaya: {value}.",
        "warranty_months": "Wagakeem kalaya: masa {value}.",
        "price": "Anumatha mila: {value} LKR.",
        "returns_days": "Apasu bharadeema salaka baleeme kalaya: dina {value}.",
        "delivery_available": "Sriju bedahareema {value}.",
        "care": "{value}",
        "cooking": "{value}",
    },
}

GUIDANCE = {
    "soft_sponge": (
        "Wash with a soft sponge.",
        "මෘදු ස්පොන්ජියකින් සෝදන්න.",
        "மென்மையான கடற்பஞ்சால் கழுவவும்.",
        "Mrudu sponge ekakin sodanna.",
    ),
    "cool_before_washing": (
        "Let it cool before washing.",
        "සේදීමට පෙර සිසිල් වීමට ඉඩ දෙන්න.",
        "கழுவும் முன் குளிர விடவும்.",
        "Sedimata pera sisil wenna denna.",
    ),
    "low_medium_heat": (
        "Use low to medium heat.",
        "අඩු හෝ මධ්‍යම උෂ්ණත්වය භාවිත කරන්න.",
        "குறைந்த அல்லது மிதமான வெப்பத்தைப் பயன்படுத்தவும்.",
        "Adu ho madhyama ushnaathwaya bhavitha karanna.",
    ),
    "no_empty_preheating": (
        "Do not preheat an empty pan.",
        "හිස් භාජනය පෙර රත් නොකරන්න.",
        "காலிப் பாத்திரத்தை முன்கூட்டியே சூடாக்க வேண்டாம்.",
        "His bhajanaya pera rath nokaranna.",
    ),
}


def validate_fact(fact):
    fact = ApprovedFact.model_validate(fact)
    units = {
        "size_cm": "cm",
        "coating": "text",
        "warranty_months": "months",
        "price": "LKR",
        "returns_days": "days",
        "delivery_available": "boolean",
        "care": "text",
        "cooking": "text",
        "induction_compatible": "boolean",
        "dishwasher_safe": "boolean",
    }
    if fact.unit != units[fact.predicate] or len(set(fact.conditions)) != len(
        fact.conditions
    ):
        raise ValueError("Invalid canonical fact")
    if fact.predicate in {"size_cm", "warranty_months", "price", "returns_days"}:
        if not re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.\d{1,2})?", fact.value):
            raise ValueError("Unsupported numerical representation")
        try:
            value = Decimal(fact.value)
        except InvalidOperation:
            raise ValueError("Invalid numerical fact") from None
        if not value.is_finite() or value < 0 or str(value) != fact.value:
            raise ValueError("Noncanonical numerical fact")
        if not re.search(
            r"(?<![\d.])" + re.escape(fact.value) + r"(?!\d|\.\d)", fact.quote
        ):
            raise ValueError("Numerical fact missing from source")
        if (
            fact.predicate in {"warranty_months", "returns_days"}
            and value != value.to_integral_value()
        ):
            raise ValueError("Whole period required")
    elif fact.predicate in {
        "delivery_available",
        "induction_compatible",
        "dishwasher_safe",
    } and fact.value not in {"true", "false"}:
        raise ValueError("Invalid delivery fact")
    elif fact.predicate == "coating" and fact.value not in {"Nonstick", "Ceramic"}:
        raise ValueError("Unsupported coating")
    elif fact.predicate in {"care", "cooking"} and fact.value not in GUIDANCE:
        raise ValueError("Unsupported guidance")
    return fact


def render_fact(fact, language):
    base = {"si-en": "si", "ta-en": "ta"}.get(language, language)
    if base not in TEMPLATES:
        raise ValueError("Unsupported response language")
    value = fact.value
    if fact.predicate in {"care", "cooking"}:
        value = GUIDANCE[value][["en", "si", "ta", "si-Latn"].index(base)]
    if fact.predicate == "delivery_available":
        values = {
            "en": ("available", "not available"),
            "si": ("ලබා ගත හැක", "ලබා ගත නොහැක"),
            "ta": ("உள்ளது", "இல்லை"),
            "si-Latn": ("labagatha haka", "labagatha noheka"),
        }
        value = values[base][0 if value == "true" else 1]
    compatibility = {
        "en": {
            "induction_compatible": (
                "Verified induction compatibility.",
                "Not verified as induction compatible.",
            ),
            "dishwasher_safe": ("Verified as dishwasher safe.", "Not dishwasher safe."),
        },
        "si": {
            "induction_compatible": (
                "ඉන්ඩක්ෂන් භාවිතයට අනුකූල බව තහවුරු කර ඇත.",
                "ඉන්ඩක්ෂන් භාවිතයට අනුකූල බව තහවුරු කර නැත.",
            ),
            "dishwasher_safe": (
                "පිඟන් සෝදන යන්ත්‍ර භාවිතයට සුදුසු බව තහවුරු කර ඇත.",
                "පිඟන් සෝදන යන්ත්‍ර භාවිතයට සුදුසු නැත.",
            ),
        },
        "ta": {
            "induction_compatible": (
                "இண்டக்ஷன் பயன்பாட்டுக்கு ஏற்றது என உறுதிப்படுத்தப்பட்டுள்ளது.",
                "இண்டக்ஷன் பயன்பாட்டுக்கு ஏற்றது என உறுதிப்படுத்தப்படவில்லை.",
            ),
            "dishwasher_safe": (
                "பாத்திரம் கழுவும் இயந்திரத்துக்கு ஏற்றது என உறுதிப்படுத்தப்பட்டுள்ளது.",
                "பாத்திரம் கழுவும் இயந்திரத்துக்கு ஏற்றதல்ல.",
            ),
        },
        "si-Latn": {
            "induction_compatible": (
                "Induction bhavithayata anukula bawa thahawuru kara atha.",
                "Induction bhavithayata anukula bawa thahawuru kara natha.",
            ),
            "dishwasher_safe": (
                "Dishwasher bhavithayata sudusu bawa thahawuru kara atha.",
                "Dishwasher bhavithayata sudusu natha.",
            ),
        },
    }
    clause = (
        compatibility[base][fact.predicate][0 if fact.value == "true" else 1]
        if fact.predicate in compatibility[base]
        else TEMPLATES[base][fact.predicate].format(value=value)
    )
    text = fact.subject + ": " + clause
    text += " " + " ".join(CONDITIONS[base][condition] for condition in fact.conditions)
    if language in {"si-en", "ta-en"}:
        text += "\n" + render_fact(fact, "en")
    return text.strip()


PRIMARY_PREDICATES = {
    "specifications": {"size_cm", "coating"},
    "comparison": {"size_cm", "coating"},
    "warranty": {"warranty_months"},
    "price": {"price"},
    "returns": {"returns_days"},
    "delivery": {"delivery_available"},
    "care": {"care"},
    "cooking": {"cooking"},
}
REQUIREMENT_PREDICATES = {
    "induction_required": "induction_compatible",
    "dishwasher_required": "dishwasher_safe",
}


def requested_coverage(information, requirements=(), requested_predicates=None):
    primary = set(PRIMARY_PREDICATES.get(information, set()))
    needed = {REQUIREMENT_PREDICATES[r] for r in requirements}
    # Compatibility is itself a specification for broad specification questions.
    if information == "specifications":
        primary |= needed
    if requested_predicates is not None:
        if not requested_predicates or not set(requested_predicates).issubset(primary):
            raise ValueError("Requested predicates do not match the information topic")
        primary = set(requested_predicates)
    return primary, needed


def facts_cover_request(
    facts,
    information,
    *,
    requirements=(),
    requested_predicates=None,
    subjects=(),
    comparison_subjects=(),
):
    primary, _ = requested_coverage(information, requirements, requested_predicates)
    facts = [validate_fact(f) for f in facts]
    groups = (
        [[f for f in facts if f.subject == subject] for subject in comparison_subjects]
        if comparison_subjects
        else [facts]
    )
    for group in groups:
        predicates = {f.predicate for f in group}
        if not primary.intersection(predicates):
            return False
        if requested_predicates is not None and not primary.issubset(predicates):
            return False
    for subject in subjects:
        for requirement in requirements:
            if not any(
                f.subject == subject
                and f.predicate == REQUIREMENT_PREDICATES[requirement]
                and f.value == "true"
                for f in facts
            ):
                return False
    return True


def grounded_conversation_answer(
    value,
    language,
    sources,
    information="general",
    *,
    requirements=(),
    subjects=(),
    requested_predicates=None,
    comparison_subjects=(),
):
    """Do not trust provider paraphrases, numbers, negation or added prose."""
    draft = ConversationDraft.model_validate(value)
    if draft.language != language or draft.outcome != "answer" or not draft.claims:
        raise AIProviderError("ungrounded_response")
    available = {(s.document_id, s.chunk_id): s for s in sources}
    citations, rendered = [], []
    primary, needed_predicates = requested_coverage(
        information, requirements, requested_predicates
    )
    for claim in draft.claims:
        source = available.get((claim.document_id, claim.chunk_id))
        fact = validate_fact(claim.fact)
        supported = primary | needed_predicates
        if fact.predicate not in supported:
            raise AIProviderError("ungrounded_response")
        if (
            not source
            or fact.model_dump() not in source.facts
            or fact.quote not in source.content
        ):
            raise AIProviderError("ungrounded_response")
        text = render_fact(fact, language)
        base = {"si-en": "si", "ta-en": "ta"}.get(language, language)
        date_labels = {
            "en": ("Effective from", "Effective until"),
            "si": ("බලපැවැත්වෙන ආරම්භය", "බලපැවැත්වෙන අවසානය"),
            "ta": ("நடைமுறைத் தொடக்கம்", "நடைமுறை முடிவு"),
            "si-Latn": ("Balapawathwena arambhaya", "Balapawathwena awasanaya"),
        }
        for label, date in zip(
            date_labels[base], (source.valid_from, source.valid_until), strict=True
        ):
            if date:
                text += f" {label}: {date}."
        rendered.append(text)
        citations.append(
            {
                "document_id": source.document_id,
                "chunk_id": source.chunk_id,
                "quote": fact.quote,
                "title": source.title,
                "score": source.score,
                "content_hash": source.content_hash,
                "revision_id": source.revision_id,
                "manifest_hash": source.manifest_hash,
                "fact_id": fact.id,
            }
        )
    if requirements and not subjects:
        subjects = {f["subject"] for s in sources for f in s.facts}
    if not facts_cover_request(
        [c.fact for c in draft.claims],
        information,
        requirements=requirements,
        requested_predicates=requested_predicates,
        subjects=subjects,
        comparison_subjects=comparison_subjects,
    ):
        raise AIProviderError("ungrounded_response")
    return {
        "outcome": "answer",
        "language": language,
        "response": "\n\n".join(rendered),
        "citations": citations,
        "requires_review": True,
        "claims_validated": True,
        "requested_information": information,
        "requested_predicates": requested_predicates,
        "requirements": sorted(requirements),
    }
