"""Explicit draft-only processing; never enqueues or imports outbound services."""

from dataclasses import asdict
from datetime import timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, case, exists, func, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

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


def revalidate_sources(session, result):
    """Validate all citations as one transaction-scoped evidence snapshot."""
    from app.services.knowledge_lifecycle import published_batch

    try:
        citations = result["citations"]
        if not isinstance(citations, list) or len(citations) > 3:
            return False
        references = [
            (
                citation,
                UUID(citation["document_id"]),
                UUID(citation["chunk_id"]),
                UUID(citation["revision_id"]),
            )
            for citation in citations
        ]
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    batch = published_batch(
        session,
        [revision for _, _, _, revision in references],
        document_ids=[document for _, document, _, _ in references],
        chunk_ids=[chunk for _, _, chunk, _ in references],
    )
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
    return True


def eligible_for_review(session, job):
    """Caller owns the decision transaction. Acquire source, conversation, then claim."""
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
        and job.source_hash == content_hash(source.body)
        and current_source(session, conversation, source)
        and job.result is not None
        and revalidate_sources(session, job.result)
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


def process_message(engine, message_id, provider, retriever, *, before_claim=None):
    """No automatic retry of an existing/stale job; no automatic customer-facing action."""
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
        preferred = source.conversation.identity.customer.preferred_language
        context = build_context(session, source) if len(source.body) <= 4000 else []
        job = AIProcessing(
            ownership_generation=conversation.ownership_generation,
            source_message_id=source.id,
            is_test_data=source.is_test_data,
            source_hash=content_hash(source.body),
            status="running",
            provider=provider.name,
            model=provider.model,
        )
        session.add(job)
        session.flush()
        if not current_source(session, conversation, source):
            job.status = "completed"
            job.error_code = "superseded"
            # No provider decision was made; preserve the supersession reason alone.
            job.finished_at = session.scalar(select(func.now()))
            return view(session, job)
        identifier, source_hash = job.id, job.source_hash
    # Durable claim precedes all external calls. No DB transaction spans provider I/O.
    language = preferred if preferred in LANGUAGES else "en"
    decision_metadata = None
    usage, error_code = {}, None
    try:
        if not context:
            result = fallback("clarification_required", language)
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
        conversation = lock_conversation(session, current.conversation_id)
        job = session.get(AIProcessing, identifier, with_for_update=True)
        if job.status != "running":
            return view(
                session, job
            )  # Another operator already quarantined this expired claim.
        if current is None or content_hash(current.body) != source_hash:
            error_code, result = "source_changed", fallback("provider_error", language)
        elif (
            job.ownership_generation != conversation.ownership_generation
            or not current_source(session, conversation, current)
        ):
            error_code = "superseded"
        elif not revalidate_sources(session, result):
            result = fallback("insufficient_knowledge", language)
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
