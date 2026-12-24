"""Explicit draft-only processing; never enqueues or imports outbound services."""

from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, case, exists, func, or_, select, tuple_
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, aliased

from app.core.config import get_settings
from app.integrations.ai import AIProviderError, ContextMessage, Draft, Understanding
from app.models.domain import (
    AIProcessing,
    Conversation,
    Message,
    WhatsAppOutbound,
)
from app.services.knowledge_retrieval import content_hash

LANGUAGES = {"en", "si", "ta", "si-Latn", "si-en", "ta-en"}
HANDOFF_INTENTS = {
    "price",
    "availability",
    "order",
    "policy",
    "refund",
    "complaint",
    "sensitive",
    "unsupported",
}
TEXT = {
    "en": {
        "answer": "Verified source excerpts:",
        "clarification_required": "Please clarify your question and preferred language.",
        "human_handoff": "A staff member needs to review this request. I cannot confirm those details.",
        "insufficient_knowledge": "I do not have verified information to answer that. A staff member needs to confirm it.",
        "provider_error": "I cannot prepare a reliable response right now. Please ask a staff member.",
    },
    "si": {
        "answer": "තහවුරු කළ මූලාශ්‍රයෙන් උපුටාගත් තොරතුරු:",
        "clarification_required": "කරුණාකර ඔබේ ප්‍රශ්නය සහ කැමති භාෂාව පැහැදිලි කරන්න.",
        "human_handoff": "මෙම ඉල්ලීම කාර්ය මණ්ඩලයේ අයෙකු පරීක්ෂා කළ යුතුයි. එම විස්තර මට තහවුරු කළ නොහැක.",
        "insufficient_knowledge": "මේ සඳහා පිළිතුරු දීමට තහවුරු කළ තොරතුරු මා සතුව නැහැ. කරුණාකර කාර්ය මණ්ඩලයෙන් විමසන්න.",
        "provider_error": "මේ මොහොතේ විශ්වාසදායක පිළිතුරක් සකස් කළ නොහැක. කරුණාකර කාර්ය මණ්ඩලයෙන් විමසන්න.",
    },
    "ta": {
        "answer": "சரிபார்க்கப்பட்ட ஆதாரத்திலிருந்து மேற்கோள்கள்:",
        "clarification_required": "உங்கள் கேள்வியையும் விருப்பமான மொழியையும் தெளிவுபடுத்தவும்.",
        "human_handoff": "இந்தக் கோரிக்கையை பணியாளர் ஒருவர் பரிசீலிக்க வேண்டும். அந்த விவரங்களை என்னால் உறுதிப்படுத்த முடியாது.",
        "insufficient_knowledge": "இதற்கு பதிலளிக்க சரிபார்க்கப்பட்ட தகவல் என்னிடம் இல்லை. பணியாளரிடம் உறுதிப்படுத்தவும்.",
        "provider_error": "இப்போது நம்பகமான பதிலைத் தயாரிக்க முடியவில்லை. பணியாளரிடம் கேட்கவும்.",
    },
    "si-Latn": {
        "answer": "Thahawuru kala mulashrayen uputagath thorathuru:",
        "clarification_required": "Karunakara obe prashnaya saha kamathi bhashawa pahadili karanna.",
        "human_handoff": "Me illima karya mandalaye keneku pariksha kala yuthuyi. E thorathuru mata thahawuru kala noheka.",
        "insufficient_knowledge": "Me sandaha thahawuru kala thorathuru ma sathuwa nehe. Karunakara karya mandalayen vimasanna.",
        "provider_error": "Dan vishwasaniya pilithurak sakas kala noheka. Karunakara karya mandalayen vimasanna.",
    },
}


def fallback(outcome, language):
    language = language if language in LANGUAGES else "en"
    base = {"si-en": "si", "ta-en": "ta"}.get(language, language)
    response = TEXT[base][outcome]
    if language in {"si-en", "ta-en"}:
        response += "\n" + TEXT["en"][outcome]
    return {
        "outcome": outcome,
        "language": language,
        "response": response,
        "citations": [],
        "requires_review": True,
    }


def ordering(message=Message):
    return (
        case(
            (
                message.provider_timestamp <= message.created_at + timedelta(minutes=5),
                message.provider_timestamp,
            ),
            else_=message.created_at,
        ),
        func.coalesce(message.acceptance_sequence, 0),
        message.id,
    )


def lock_conversation(session, conversation_id):
    return session.get(
        Conversation, conversation_id, with_for_update=True, populate_existing=True
    )


def set_staff_owned(session, conversation_id, owned: bool):
    conversation = lock_conversation(session, conversation_id)
    if conversation.staff_owned != owned:
        conversation.staff_owned = owned
        conversation.ownership_generation += 1


def current_source(session, conversation, source):
    if conversation.staff_owned or conversation.status != "open":
        return False
    newest = session.scalar(
        select(Message.id)
        .where(
            Message.conversation_id == conversation.id, Message.direction == "inbound"
        )
        .order_by(*(field.desc() for field in ordering()))
        .limit(1)
    )
    return newest == source.id


def build_context(session, source):
    # No internal notes, cross-conversation history, or unsent outbox text.
    sent = exists(
        select(WhatsAppOutbound.id).where(
            WhatsAppOutbound.message_id == Message.id,
            WhatsAppOutbound.state.in_(["sent", "delivered", "read"]),
        )
    )
    boundary = aliased(Message)
    rows = session.scalars(
        select(Message)
        .where(
            Message.conversation_id == source.conversation_id,
            tuple_(*ordering())
            < select(*ordering(boundary))
            .where(boundary.id == source.id)
            .scalar_subquery(),
            or_(
                Message.direction == "inbound",
                and_(Message.direction == "outbound", sent),
            ),
        )
        .order_by(*(field.desc() for field in ordering()))
        .limit(7)
    ).all()
    context = [
        ContextMessage(
            "user" if item.direction == "inbound" else "assistant", item.body[:1000]
        )
        for item in reversed(rows)
    ]
    context.append(ContextMessage("user", source.body))
    return context


def validated_answer(draft, language, sources):
    draft = Draft.model_validate(draft)
    if draft.language != language:
        raise AIProviderError("invalid_response")
    if draft.outcome != "answer":
        return fallback(draft.outcome, language)
    available = {source.chunk_id: source for source in sources}
    if not draft.citations or draft.answer_text != "\n\n".join(
        c.quote for c in draft.citations
    ):
        raise AIProviderError("ungrounded_response")
    citations = []
    for citation in draft.citations:
        source = available.get(citation.chunk_id)
        if (
            not source
            or source.document_id != citation.document_id
            or citation.quote not in source.content
        ):
            raise AIProviderError("ungrounded_response")
        citations.append(
            {
                **citation.model_dump(),
                "title": source.title,
                "score": source.score,
                "content_hash": source.content_hash,
                "revision_id": source.revision_id,
                "manifest_hash": source.manifest_hash,
            }
        )
    result = fallback("answer", language)
    result["response"] += "\n\n" + draft.answer_text
    result["citations"] = citations
    return result


def source_references(result):
    citations = result["citations"]
    if not isinstance(citations, list) or len(citations) > 3:
        raise ValueError("Bounded citations required")
    return [
        (
            citation,
            UUID(citation["document_id"]),
            UUID(citation["chunk_id"]),
            UUID(citation["revision_id"]),
        )
        for citation in citations
    ]


def result_evidence(session, result, variant_ids=()):
    """Collect the entire decision lock set, including fallback discovery heads."""
    from app.services.knowledge_lifecycle import published_batch

    references = source_references(result)
    return published_batch(
        session,
        [revision for _, _, _, revision in references],
        document_ids=[document for _, document, _, _ in references],
        chunk_ids=[chunk for _, _, chunk, _ in references],
        variant_ids=variant_ids,
    )


def revalidate_sources(
    session, result, *, variant_ids=(), format_version=1, discovery=None
):
    """Always acquire a fresh decision snapshot in the caller's transaction."""
    try:
        batch = result_evidence(session, result, variant_ids)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    return _sources_valid(
        result, batch, variant_ids, format_version=format_version, discovery=discovery
    )


def _sources_valid(result, batch, variant_ids=(), *, format_version=1, discovery=None):
    """Pure validation; private to this transaction's finalization path."""
    try:
        references = source_references(result)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    citations = result["citations"]
    if (
        result.get("requires_review") is not True
        or not isinstance(result.get("language"), str)
        or result.get("language") not in LANGUAGES
        or format_version not in (1, 2)
    ):
        return False
    canonical = (
        format_version == 2 and result.get("outcome") == "answer" and bool(citations)
    )
    if (
        format_version == 2
        and result.get("outcome") == "answer"
        and isinstance(discovery, dict)
        and (
            result["language"] != discovery["response_language"]
            or discovery["intent"]
            in {
                "complaint",
                "sensitive",
                "unsupported",
                "availability",
                "order",
                "refund",
            }
            or "damaged_coating"
            in discovery["preferences"].get("constraints", {}).get("value", [])
        )
    ):
        return False
    if canonical and result.get("claims_validated") is not True:
        return False
    scope = None
    if canonical:
        from app.services.evidence_context import DecisionContext

        try:
            scope = DecisionContext(discovery, batch)
            if (
                result["language"] != discovery["response_language"]
                or result.get("requested_information") != scope.information
                or result.get("requested_predicates") != scope.requested_predicates
                or result.get("requirements") != sorted(scope.requirements)
            ):
                return False
        except (KeyError, ValueError, TypeError):
            return False
    if not set(variant_ids).issubset(batch.valid_variants):
        return False
    canonical_sources = []
    for citation, document_id, chunk_id, revision_id in references:
        chunk = batch.chunks.get(chunk_id)
        revision = batch.revisions.get(revision_id)
        if (
            revision_id not in batch.valid_revisions
            or not chunk
            or not revision
            or revision.document_id != document_id
            or chunk.document_id != document_id
            or chunk.revision_id != revision_id
            or citation.get("manifest_hash") != revision.manifest_hash
            or content_hash(chunk.content) != citation.get("content_hash")
            or not isinstance(citation.get("quote"), str)
            or not citation["quote"]
            or citation["quote"] not in chunk.content
        ):
            return False
        if canonical:
            from app.integrations.ai import Source

            if not scope.applicable(revision):
                return False

            canonical_sources.append(
                Source(
                    str(document_id),
                    str(chunk_id),
                    revision.manifest["title"],
                    chunk.content,
                    content_hash(chunk.content),
                    0,
                    str(revision_id),
                    revision.manifest_hash,
                    tuple(
                        f
                        for f in revision.manifest.get("facts", [])
                        if f.get("chunk_position")
                        == chunk.position
                        - min(
                            c.position
                            for c in batch.chunks.values()
                            if c.revision_id == revision_id
                        )
                        and f.get("quote") in chunk.content
                    ),
                    revision.manifest["valid_from"],
                    revision.manifest["valid_until"],
                )
            )
    if canonical:
        from app.integrations.conversation import ConversationDraft, FactualClaim
        from app.services.fact_grounding import grounded_conversation_answer

        try:
            claims = []
            for citation, source in zip(citations, canonical_sources, strict=True):
                fact = next(
                    f
                    for f in source.facts
                    if f["id"] == citation.get("fact_id")
                    and f["quote"] == citation["quote"]
                )
                if not scope.fact_subject(
                    batch.revisions[UUID(source.revision_id)], fact
                ):
                    return False
                claims.append(
                    FactualClaim(
                        document_id=source.document_id,
                        chunk_id=source.chunk_id,
                        fact=fact,
                    )
                )
            regenerated = grounded_conversation_answer(
                ConversationDraft(
                    outcome="answer",
                    language=result["language"],
                    answer_text="",
                    citations=[],
                    claims=claims,
                ),
                result["language"],
                canonical_sources,
                result["requested_information"],
                requirements=result.get("requirements", []),
                subjects=scope.subjects if scope.requirements else (),
                requested_predicates=scope.requested_predicates,
                comparison_subjects=scope.subjects if len(scope.variants) > 1 else (),
            )
            if len(scope.variants) > 1 and {
                batch.revisions[UUID(s.revision_id)].variant_id
                for s in canonical_sources
            } != set(scope.variants):
                return False
            if (
                regenerated["response"] != result.get("response")
                or result.get("requires_review") is not True
            ):
                return False
        except (KeyError, ValueError, TypeError, StopIteration, AIProviderError):
            return False
        return True
    # Legacy compatibility is still validated, never a flag-controlled bypass.
    if result.get("claims_validated") is not None:
        return False
    outcome, language = result.get("outcome"), result["language"]
    if format_version == 1 and outcome == "answer" and citations:
        expected = (
            fallback("answer", language)["response"]
            + "\n\n"
            + "\n\n".join(c["quote"] for c in citations)
        )
        return result.get("response") == expected
    if citations:
        return False
    if format_version == 2 and outcome == "answer":
        from app.services.conversation_discovery import conversational_message

        return any(
            result.get("response")
            == conversational_message(kind, language, "answer")["response"]
            for kind in ("greeting", "closing")
        )
    if outcome in {
        "clarification_required",
        "human_handoff",
        "insufficient_knowledge",
        "provider_error",
    }:
        if result.get("response") == fallback(outcome, language)["response"]:
            return True
        if format_version == 2 and outcome == "clarification_required":
            from app.services.conversation_discovery import conversational_message

            return any(
                result.get("response")
                == conversational_message(kind, language)["response"]
                for kind in ("size", "product", "coating", "market", "conflict")
            )
    return False


def eligible_for_review(session, job):
    """Caller owns the decision transaction. Acquire source, conversation, then claim."""
    from app.services.conversation_discovery import state_variants
    from app.services.discovery_integrity import requires_discovery, valid_stored_state

    source = session.scalar(
        select(Message)
        .join(AIProcessing, AIProcessing.source_message_id == Message.id)
        .where(AIProcessing.id == job.id)
        .with_for_update(read=True, of=Message)
        .execution_options(populate_existing=True)
    )
    if source is None:
        return False
    conversation = lock_conversation(session, source.conversation_id)
    job = session.get(
        AIProcessing, job.id, with_for_update={"read": True}, populate_existing=True
    )
    if job is None or job.status != "completed":
        return False
    if not isinstance(job.result, dict):
        return False
    if job.format_version == 2:
        if (
            not valid_stored_state(session, conversation)
            or job.discovery_version is None
        ):
            return False
        metadata = job.understanding
        if metadata is not None and (
            not isinstance(metadata, dict) or metadata.get("schema_version") != 2
        ):
            return False
        if job.outcome == "answer":
            if not isinstance(conversation.discovery_state, dict):
                return False
            if job.result.get("citations") and job.result.get("requirements") != sorted(
                set(
                    conversation.discovery_state["preferences"]
                    .get("constraints", {})
                    .get("value", [])
                )
                & {"induction_required", "dishwasher_required"}
            ):
                return False
            if (
                not metadata
                or not conversation.discovery_state
                or metadata.get("discovery_state") != conversation.discovery_state
                or conversation.discovery_state["source_message_id"] != str(source.id)
            ):
                return False
            if not job.result.get("citations") and (
                not isinstance(metadata.get("discovery"), dict)
                or metadata["discovery"].get("action") not in {"greeting", "closing"}
                or metadata.get("intent")
                in {
                    "complaint",
                    "sensitive",
                    "unsupported",
                    "availability",
                    "order",
                    "refund",
                }
                or "damaged_coating"
                in conversation.discovery_state["preferences"]
                .get("constraints", {})
                .get("value", [])
            ):
                return False
    elif (
        requires_discovery(session, conversation)
        or job.discovery_version is not None
        or job.understanding is not None
        and (
            not isinstance(job.understanding, dict)
            or job.understanding.get("schema_version") not in (None, 1)
        )
    ):
        return False
    return (
        job is not None
        and job.source_message_id == source.id
        and job.status == "completed"
        and job.error_code is None
        and job.outcome
        in {
            "answer",
            "clarification_required",
            "insufficient_knowledge",
            "human_handoff",
        }
        and job.ownership_generation == conversation.ownership_generation
        and (
            job.discovery_version is None
            or job.discovery_version == conversation.discovery_version
        )
        and job.source_hash == content_hash(source.body)
        and current_source(session, conversation, source)
        and job.result is not None
        and job.result.get("outcome") == job.outcome
        and revalidate_sources(
            session,
            job.result,
            variant_ids=state_variants(conversation.discovery_state)
            if job.discovery_version is not None
            else (),
            format_version=job.format_version,
            discovery=conversation.discovery_state if job.format_version == 2 else None,
        )
    )


def view(session, job):
    return {
        "eligible_for_review": eligible_for_review(session, job),
        "id": str(job.id),
        "status": job.status,
        "result": job.result,
        "error_code": job.error_code,
    }


def quarantine_expired(processing, now):
    if processing.status == "running" and processing.created_at < now - timedelta(
        minutes=15
    ):
        processing.status = "uncertain"
        processing.outcome = "provider_error"
        processing.error_code = "interrupted"
        processing.result = fallback("provider_error", "en")
        processing.finished_at = now


class InvalidInboundSource(ValueError):
    pass


def process_message(
    engine, message_id, provider, retriever, *, before_claim=None, before_finalize=None,
    evaluation_scope=None,
):
    """No automatic retry of an existing/stale job; no automatic customer-facing action.

    before_claim(session, source) checks admission and, by default, finalization.
    before_finalize(session, source, claim_id) replaces only that final check for
    callers whose admission rules require the absence of a processing claim.
    Both hooks run with the source locked before conversation/processing locks.
    """
    if evaluation_scope is not None:
        from app.evaluation.real_config import EvaluationScope

        if type(evaluation_scope) is not EvaluationScope:
            raise AIProviderError("configuration")
        settings = evaluation_scope.validate(engine, provider, retriever)
        original_claim, original_finalize = before_claim, before_finalize

        def scoped_claim(session, source):
            evaluation_scope.admission(session, source)
            if original_claim:
                original_claim(session, source)

        def scoped_finalize(session, source, claim_id):
            evaluation_scope.admission(session, source)
            if original_finalize:
                original_finalize(session, source, claim_id)
            elif original_claim:
                original_claim(session, source)

        before_claim, before_finalize = scoped_claim, scoped_finalize
    else:
        settings = get_settings()
    from app.services.discovery_integrity import requires_discovery

    conversation_mode = settings.ai_conversation_enabled
    if conversation_mode and evaluation_scope is None and (
        provider.name != "mock"
        or settings.ai_provider != "mock"
        or settings.ai_openai_enabled
        or settings.ai_scheduling_enabled
        or settings.whatsapp_outbound_enabled
        or settings.ai_openai_synthetic_trial
    ):
        raise AIProviderError("configuration")
    proposed_state = None
    with Session(engine) as session, session.begin():
        source = session.get(Message, message_id, with_for_update=True)
        if source is None or source.direction != "inbound":
            raise InvalidInboundSource("Existing inbound message required")
        if before_claim is not None:
            before_claim(session, source)
        conversation = lock_conversation(session, source.conversation_id)
        existing = session.scalar(
            select(AIProcessing).where(AIProcessing.source_message_id == message_id)
        )
        if existing:
            quarantine_expired(existing, session.scalar(select(func.now())))
            return view(session, existing)
        if not conversation_mode and requires_discovery(session, conversation):
            # Disabling the feature never downgrades an established conversation.
            raise AIProviderError("configuration")
        preferred = source.conversation.identity.customer.preferred_language
        base_version = conversation.discovery_version
        generation = conversation.ownership_generation
        previous = deepcopy(conversation.discovery_state) if conversation_mode else None
        context = build_context(session, source) if len(source.body) <= 4000 else []
        job = AIProcessing(
            ownership_generation=conversation.ownership_generation,
            source_message_id=source.id,
            is_test_data=source.is_test_data,
            source_hash=content_hash(source.body),
            status="running",
            provider=provider.name,
            model=provider.model,
            discovery_version=base_version if conversation_mode else None,
            format_version=2 if conversation_mode else 1,
        )
        session.add(job)
        session.flush()
        if conversation_mode:
            from app.services.discovery_integrity import valid_stored_state

            if not valid_stored_state(session, conversation):
                job.status, job.outcome, job.error_code = (
                    "failed",
                    "provider_error",
                    "invalid_discovery_state",
                )
                job.result = fallback("provider_error", "en")
                job.finished_at = session.scalar(select(func.clock_timestamp()))
                return view(session, job)
        if not current_source(session, conversation, source):
            job.status = "completed"
            job.error_code = "superseded"
            # No provider decision was made; preserve the supersession reason alone.
            job.finished_at = session.scalar(select(func.now()))
            return view(session, job)
        identifier, source_hash = job.id, job.source_hash
    # Durable claim precedes all external calls. No DB transaction spans provider I/O.
    language = preferred if preferred in LANGUAGES else "en"
    if (
        conversation_mode
        and previous
        and previous.get("ownership_generation") == generation
        and previous.get("response_language") in LANGUAGES
    ):
        language = previous["response_language"]
    decision_metadata = None
    usage, error_code = {}, None
    try:
        if not context:
            result = fallback("clarification_required", language)
        elif conversation_mode:
            from app.services.conversation_discovery import execute_turn

            result, proposed_state, usage, decision_metadata = execute_turn(
                engine,
                provider,
                retriever,
                context,
                preferred,
                previous,
                message_id,
                source_hash,
                generation,
                base_version,
                settings.ai_knowledge_market,
            )
            language = result["language"]
        else:
            analysis = provider.analyze(context, preferred)
            understanding = Understanding.model_validate(analysis.value)
            decision_metadata = {"schema_version": 1, **understanding.model_dump()}
            usage["analysis"] = asdict(analysis.usage)
            language = (
                understanding.explicit_language
                if understanding.explicit_language in LANGUAGES
                else preferred
                if preferred in LANGUAGES
                else understanding.language
                if understanding.language in LANGUAGES
                else "en"
            )
            if understanding.confidence < 0.7 or understanding.language == "unknown":
                result = fallback("clarification_required", language)
            elif understanding.intent in HANDOFF_INTENTS:
                result = fallback("human_handoff", language)
            else:
                from app.services.knowledge_retrieval import ProductAwareRetriever

                retrieved = (
                    retriever.search_context(
                        [m.text for m in context if m.role == "user"], language=language
                    )
                    if isinstance(retriever, ProductAwareRetriever)
                    else retriever.search(context[-1].text)
                )
                usage["embedding"] = asdict(retrieved.usage)
                if retrieved.outcome in {"clarification_required", "human_handoff"}:
                    result = fallback(retrieved.outcome, language)
                elif not retrieved.sources:
                    result = fallback("insufficient_knowledge", language)
                else:
                    composed = provider.compose(context, language, retrieved.sources)
                    usage["generation"] = asdict(composed.usage)
                    result = validated_answer(
                        composed.value, language, retrieved.sources
                    )
    except AIProviderError as exc:
        if getattr(exc, "response_language", None) in LANGUAGES:
            language = exc.response_language
        codes = {
            "configuration",
            "authentication",
            "rate_limited",
            "unavailable",
            "request_rejected",
            "invalid_response",
            "timeout",
            "transport",
            "incomplete_response",
            "refusal",
            "embedding_input_limit",
            "invalid_embedding",
            "ungrounded_response",
        }
        error_code = exc.code if exc.code in codes else "provider_failure"
        result = fallback("provider_error", language)
    except (ValidationError, ValueError, TypeError):
        error_code, result = "invalid_response", fallback("provider_error", language)
    with Session(engine) as session, session.begin():
        current = session.get(Message, message_id, with_for_update={"read": True})
        if current is not None:
            if before_finalize is not None:
                # Admission and finalization can have different claim requirements.
                before_finalize(session, current, identifier)
            elif before_claim is not None:
                # Existing ownership verifiers must still fence finalization.
                before_claim(session, current)
        conversation = (
            lock_conversation(session, current.conversation_id) if current else None
        )
        job = session.get(AIProcessing, identifier, with_for_update=True)
        if job.status != "running":
            return view(
                session, job
            )  # Another operator already quarantined this expired claim.
        if current is None or content_hash(current.body) != source_hash:
            error_code, result = "source_changed", fallback("provider_error", language)
        elif (
            job.ownership_generation != conversation.ownership_generation
            or (conversation_mode and conversation.discovery_version != base_version)
            or (not conversation_mode and requires_discovery(session, conversation))
            or not current_source(session, conversation, current)
        ):
            error_code = "superseded"
        elif conversation_mode and not valid_stored_state(session, conversation):
            error_code, result = (
                "invalid_discovery_state",
                fallback("provider_error", language),
            )
        else:
            from app.services.conversation_discovery import state_variants
            from app.services.discovery_integrity import valid_proposed_state

            if proposed_state is not None and (
                not isinstance(proposed_state, dict)
                or proposed_state.get("source_message_id") != str(current.id)
                or proposed_state.get("source_hash") != source_hash
                or proposed_state.get("ownership_generation") != generation
                or not valid_proposed_state(
                    session, conversation, proposed_state, base_version + 1
                )
            ):
                error_code, result = (
                    "invalid_discovery_proposal",
                    fallback("provider_error", language),
                )
                proposed_state, decision_metadata = None, None

            candidates = state_variants(proposed_state)
            previous_candidates = (
                state_variants(conversation.discovery_state)
                if conversation_mode
                else set()
            )
            batch = result_evidence(session, result, candidates | previous_candidates)
            if not _sources_valid(
                result,
                batch,
                format_version=job.format_version,
                discovery=proposed_state,
            ):
                result = fallback("insufficient_knowledge", language)
            if proposed_state is not None and not candidates.issubset(
                batch.valid_variants
            ):
                # Preserve the explicit switch as unresolved, never resurrect the
                # previous product after invalidation of its replacement.
                proposed_state.update(
                    selected_variant_id=None,
                    selected_product_id=None,
                    product_family_id=None,
                    category_id=None,
                    candidate_variants=[],
                    comparison_variants=[],
                    pending_clarification="product",
                )
                result = fallback("insufficient_knowledge", language)
            if proposed_state is not None:
                try:
                    # Locks were acquired before this savepoint and survive its
                    # rollback: source, queue fence, conversation, processing.
                    with session.begin_nested():
                        conversation.discovery_state = proposed_state
                        conversation.discovery_version = base_version + 1
                        job.discovery_version = base_version + 1
                        session.flush()
                except DBAPIError as exc:
                    if (
                        getattr(exc.orig, "sqlstate", None) != "BD001"
                        or getattr(
                            getattr(exc.orig, "diag", None), "constraint_name", None
                        )
                        != "discovery_proposal"
                    ):
                        raise
                    # Only the frozen discovery guard's rejection is recoverable.
                    # Operational/commit failures retain the existing uncertainty policy.
                    session.refresh(conversation)
                    session.refresh(job)
                    if job.status != "running":
                        return view(session, job)
                    if (
                        job.ownership_generation != conversation.ownership_generation
                        or conversation.discovery_version != base_version
                        or not current_source(session, conversation, current)
                    ):
                        error_code = "superseded"
                    else:
                        error_code = "invalid_discovery_proposal"
                    result, decision_metadata = (
                        fallback("provider_error", language),
                        None,
                    )
        job.understanding = decision_metadata
        job.result, job.outcome, job.usage, job.error_code = (
            result,
            result["outcome"],
            usage,
            error_code,
        )
        job.status = "failed" if result["outcome"] == "provider_error" else "completed"
        job.finished_at = session.scalar(select(func.now()))
        return view(session, job)
