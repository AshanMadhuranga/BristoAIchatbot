"""Offline rules and fact composition only; never a language accuracy claim."""

import re

from app.evaluation.benchmarks import understanding
from app.evaluation.knowledge import load_bundle
from app.integrations.ai import MockAIProvider, ProviderResult
from app.integrations.conversation import ConversationDraft, FactualClaim
from app.services.fact_grounding import requested_coverage

LANGUAGES = {"en", "si", "ta", "si-Latn", "si-en", "ta-en"}


def word_present(text, word):
    if word.isascii():
        return bool(re.search(r"\b" + re.escape(word) + r"(?:s|ing)?\b", text))
    return word in text


def conservative_delta(message, delta, intent):
    """Accept a small complete grammar; abstain instead of dropping modifiers.

    This is an offline adapter boundary, not new application interpretation.
    Explicit semantic fixtures bypass it and retain the full existing contract.
    """
    text = message.casefold().replace("’", "'")
    products = load_bundle()[0]["products"]
    by_sku = {p["sku"]: p for p in products}
    skus = list(dict.fromkeys(re.findall(r"\bTEST-[A-Z]{2}-\d{2}\b", message.upper())))
    comparison = delta.get("requested_information") == "comparison"
    if len(skus) > (2 if comparison else 1):
        return None
    # Size numbers inside an SKU are identity, not a second customer size.
    without_skus = re.sub(r"\btest-[a-z]{2}-\d{2}\b", " ", text)
    sizes = {
        float(n)
        for n in re.findall(
            r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*(?:cm)?(?![\w.])", without_skus
        )
    }
    if len(sizes) > 1 or any(not 0 < n <= 200 for n in sizes):
        return None
    size = next(iter(sizes), None)
    if size is not None:
        if any(s in by_sku and float(by_sku[s]["diameter_cm"]) != size for s in skus):
            return None
        delta["size_cm"] = size
    # An exact identity and a named family/coating must describe the same item.
    labels = delta.get("product_labels", [])
    named = [label for label in labels if label not in skus]
    coatings = [
        c for c in ("nonstick", "ceramic") if re.search(r"\b" + c + r"\b", text)
    ]
    if len(coatings) > 1 and not comparison:
        return None
    for sku in skus:
        item = by_sku.get(sku)
        if item and (
            any(label.casefold() != item["model"].casefold() for label in named)
            or (len(coatings) == 1 and coatings[0] != item["coating"].casefold())
        ):
            return None
    if len(named) > 1 and not comparison:
        return None
    if (
        delta.get("coating")
        and named
        and any(delta["coating"].casefold() not in label.casefold() for label in named)
    ):
        return None
    # One requirement operation per turn. Mixed operations, double negatives and
    # negative product attributes require an explicit operator interpretation.
    constraints = delta.get("constraints")
    remove = bool(
        re.search(
            r"\b(?:remove|without|no longer|don'?t (?:need|want)|do not (?:need|want))\b",
            text,
        )
    )
    negative = bool(re.search(r"\b(?:not|no|never|without|don'?t)\b", text))
    if negative and not (constraints and remove):
        return None
    if constraints:
        if re.search(r"\b(?:not|don'?t)\s+(?:remove|clear)\b", text):
            return None
        if re.search(r"\b(?:but|except|only|neither|nor)\b", text) or (
            remove and re.search(r"\b(?:add|replace)\b", text)
        ):
            return None
        # Don't apply a single removal to a separately positive requirement.
        if remove and re.search(
            r"\band\s+(?:(?:i\s+)?(?:need|want|require)|add)\b", text
        ):
            return None
        delta["constraints_action"] = (
            "remove" if remove else delta["constraints_action"]
        )
    # A bounded specification request names every required predicate. Generic
    # 'specifications' keeps the established general-specification contract.
    if delta.get("requested_information") == "specifications":
        predicates = [
            p
            for word, p in (
                ("size", "size_cm"),
                ("coating", "coating"),
            )
            if word_present(text, word)
        ]
        if len(predicates) > 3:
            return None
        if predicates:
            delta["requested_predicates"] = predicates
    # Unrecognized content must not become a complete-looking factual answer.
    # Handoff remains conservative even with free-form complaint/action detail.
    if intent not in {"product_information", "general"}:
        return delta
    rest = re.sub(r"\btest-[a-z]{2}-\d{2}\b", " ", text)
    rest = re.sub(r"\b\d{1,3}(?:\.\d+)?\s*(?:cm)?\b", " ", rest)
    allowed = {
        "a",
        "an",
        "the",
        "i",
        "my",
        "me",
        "we",
        "our",
        "it",
        "this",
        "that",
        "those",
        "these",
        "is",
        "are",
        "was",
        "be",
        "do",
        "does",
        "can",
        "could",
        "would",
        "please",
        "tell",
        "about",
        "what",
        "which",
        "how",
        "much",
        "for",
        "of",
        "on",
        "in",
        "and",
        "or",
        "with",
        "to",
        "actually",
        "want",
        "need",
        "require",
        "required",
        "requirements",
        "replace",
        "add",
        "remove",
        "clear",
        "no",
        "not",
        "longer",
        "without",
        "don't",
        "only",
        "pan",
        "pans",
        "fry",
        "frying",
        "curry",
        "hopper",
        "nonstick",
        "ceramic",
        "coating",
        "coatings",
        "cm",
        "warranty",
        "warrenty",
        "price",
        "cost",
        "delivery",
        "deliver",
        "returns",
        "return",
        "refund",
        "policy",
        "clean",
        "cleaning",
        "wash",
        "washing",
        "care",
        "cook",
        "cooking",
        "recipe",
        "compare",
        "comparison",
        "specification",
        "specifications",
        "size",
        "induction",
        "dishwasher",
        "budget",
        "sensitive",
        "english",
        "sinhala",
        "tamil",
        "singlish",
        "answer",
        "new",
        "topic",
        "general",
        "information",
        "hello",
        "hi",
        "bye",
        "thank",
        "you",
        "thanks",
        "ekak",
        "kiyada",
        "wena",
        "mata",
    }
    # The documented script words are accepted as whole tokens, not arbitrary
    # sentences containing one recognizable substring.
    allowed.update(
        {
            "වගකීම",
            "මිල",
            "පිරිසිදු",
            "උය",
            "ආයුබෝවන්",
            "ස්තුතියි",
            "உத்தரவாதம்",
            "விலை",
            "சுத்த",
            "சமைய",
            "வணக்கம்",
            "நன்றி",
        }
    )
    words = re.findall(r"[^\s.,;:!?()\"/\\\-]+", rest)
    if any(word not in allowed for word in words):
        return None
    return delta


def interpret(message, language="en", explicit_language=None):
    """Conservative, disclosed rules. Operators can supply a validated delta instead."""
    text = message.casefold()
    sinhala = any("\u0d80" <= c <= "\u0dff" for c in message)
    tamil = any("\u0b80" <= c <= "\u0bff" for c in message)
    latin = bool(re.search(r"[a-z]{3}", text))
    detected = (
        ("si-en" if latin else "si")
        if sinhala
        else ("ta-en" if latin else "ta")
        if tamil
        else "si-Latn"
        if any(w in text.split() for w in ("ekak", "kiyada", "wena", "mata"))
        else language
    )
    delta = {"action": "follow_up", "requested_information": None}
    recognized = False
    topics = {
        "warranty": ("warranty", "warrenty", "වගකී", "உத்தரவாத"),
        "price": ("price", "cost", "kiyada", "මිල", "விலை"),
        "delivery": ("delivery", "deliver", "බෙදා", "விநியோக"),
        "returns": ("return", "refund policy", "ආපසු", "திருப்பி"),
        "care": ("clean", "wash", "care", "පිරිසිදු", "சுத்த"),
        "cooking": ("cook", "recipe", "උය", "சமைய"),
        "comparison": ("compare", "comparison", "සසඳ", "ஒப்பிட"),
        "general": ("general",),
        "specifications": (
            "specification",
            "size",
            "coating",
            "induction",
            "dishwasher",
        ),
    }
    matched_topics = [
        topic
        for topic, words in topics.items()
        if any(word_present(text, w) for w in words)
    ]
    # Attribute requirements may accompany one question, but two question topics
    # cannot be represented by the single-topic contract. Never select the first.
    primary = [t for t in matched_topics if t != "specifications"]
    uncertain = len(primary) > 1 or (
        "specifications" in matched_topics
        and bool(primary)
        and any(word_present(text, w) for w in ("specification", "size", "coating"))
    )
    if matched_topics:
        delta["requested_information"] = primary[0] if primary else "specifications"
        recognized = True
    sku = re.search(r"\bTEST-[A-Z]{2}-\d{2}\b", message.upper())
    if sku:
        delta.update(sku=sku.group(), action="discover")
        recognized = True
    skus = re.findall(r"\bTEST-[A-Z]{2}-\d{2}\b", message.upper())
    if len(skus) == 2 and delta.get("requested_information") == "comparison":
        delta.update(sku=None, product_labels=skus, action="discover")
    labels = [
        label
        for word, label in (
            ("nonstick fry", "Nonstick frying pan"),
            ("ceramic fry", "Ceramic frying pan"),
            ("nonstick curry", "Nonstick curry pan"),
            ("ceramic curry", "Ceramic curry pan"),
            ("hopper", "Hopper pan"),
        )
        if word in text
    ]
    if labels:
        delta.update(product_labels=labels[:2], action="discover")
        recognized = True
    size = re.search(r"(?<!\d)(\d{2})(?:\s*cm)?(?!\d)", text)
    if size and not sku:
        delta.update(size_cm=float(size.group(1)), action="refine")
        recognized = True
    for coating in ("ceramic", "nonstick"):
        if coating in text and not labels:
            delta.update(
                coating="Ceramic" if coating == "ceramic" else "Nonstick",
                action="refine",
            )
            recognized = True
    constraints = [
        v
        for word, v in (
            ("induction", "induction_required"),
            ("dishwasher", "dishwasher_required"),
            ("budget", "budget_sensitive"),
        )
        if word in text
    ]
    if constraints:
        delta["constraints"] = constraints
        delta["constraints_action"] = (
            "remove"
            if any(w in text for w in ("remove", "no longer", "don't need"))
            else "replace"
            if "replace requirements" in text
            else "add"
        )
        recognized = True
    if "clear requirements" in text:
        delta.update(constraints=[], constraints_action="replace")
        recognized = True
    if (
        delta.get("constraints") is not None
        and delta.get("requested_information") == "specifications"
        and not any(word_present(text, w) for w in ("specification", "size", "coating"))
    ):
        delta["requested_information"] = None
    intent = "product_information"
    for words, value in (
        (("complaint", "damaged", "broken", "පැමිණිලි", "புகார்"), "complaint"),
        (("refund me", "give me a refund", "process a refund"), "refund"),
        (("stock", "available"), "availability"),
        (("place an order", "buy it"), "order"),
        (("human", "staff", "agent", "weather", "bitcoin"), "unsupported"),
    ):
        if any(w in text for w in words):
            intent, recognized = value, True
            break
    if text.strip(" .!") in {"hello", "hi", "ආයුබෝවන්", "வணக்கம்"}:
        delta.update(action="greeting")
        recognized = True
    elif text.strip(" .!") in {"bye", "thank you", "thanks", "ස්තුතියි", "நன்றி"}:
        delta.update(action="closing")
        recognized = True
    if "new topic" in text:
        delta["action"] = "new_topic"
        recognized = True
    for phrase, code in (
        ("in english", "en"),
        ("in sinhala", "si"),
        ("in tamil", "ta"),
        ("in singlish", "si-Latn"),
    ):
        if phrase in text:
            explicit_language = code
            recognized = True
    delta = None if uncertain else conservative_delta(message, delta, intent)
    analysis = understanding(
        {
            "delta": delta or {},
            "intent": intent,
            "explicit_language": explicit_language,
        },
        detected,
    )
    if delta is None or (not recognized and not explicit_language):
        analysis = analysis.model_copy(
            update={"confidence": 0.0, "language": "unknown"}
        )
    return analysis


class FactProvider(MockAIProvider):
    """Select approved facts by requested coverage, independently of expectations."""

    def compose(self, context, language, sources, *, discovery=None):
        requirements = set(
            discovery["preferences"].get("constraints", {}).get("value", [])
        ) & {"induction_required", "dishwasher_required"}
        primary, needed = requested_coverage(
            discovery["requested_information"],
            requirements,
            discovery["requested_predicates"],
        )
        chosen, covered = [], set()
        for source in sources:
            for fact in source.facts:
                key = (fact["subject"], fact["predicate"])
                if key in covered or fact["predicate"] not in primary | needed:
                    continue
                if (
                    fact["predicate"] in primary
                    and discovery["requested_predicates"] is None
                    and any(s == fact["subject"] and p in primary for s, p in covered)
                ):
                    continue
                chosen.append(
                    FactualClaim(
                        document_id=source.document_id,
                        chunk_id=source.chunk_id,
                        fact=fact,
                    )
                )
                covered.add(key)
        return ProviderResult(
            ConversationDraft(
                outcome="answer",
                language=language,
                answer_text="",
                citations=[],
                claims=chosen[:3],
            )
        )
