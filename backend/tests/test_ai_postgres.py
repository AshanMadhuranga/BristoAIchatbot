"""Fictional multilingual fixtures; real PostgreSQL with restricted runtime access."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session
from test_whatsapp_postgres import engine, webhook_database  # noqa: F401

from app.integrations.ai import (
    AIProviderError,
    Citation,
    Draft,
    MockAIProvider,
    MockEmbeddingProvider,
    Understanding,
)
from app.models.domain import (
    AIProcessing,
    Conversation,
    Customer,
    CustomerChannelIdentity,
    KnowledgeChunk,
    KnowledgeDocument,
    Message,
    StaffUser,
    WhatsAppOutbound,
)
from app.models.vector import DIMENSIONS
from app.services.ai_orchestration import process_message
from app.services.knowledge_retrieval import (
    EmptyRetriever,
    PgvectorRetriever,
    content_hash,
    index_document,
)


@pytest.fixture
def databases(webhook_database, engine):  # noqa: F811
    with webhook_database.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
    admin = create_engine(
        engine.url,
        hide_parameters=True,
        connect_args={"options": f"-csearch_path={schema}"},
    )
    yield webhook_database, admin
    admin.dispose()


def inbound(runtime, body="FICTIONAL customer question", preferred=None):
    with Session(runtime) as session, session.begin():
        customer = Customer(
            display_name="FICTIONAL TEST",
            preferred_language=preferred,
            is_test_data=True,
        )
        session.add(customer)
        session.flush()
        identity = CustomerChannelIdentity(
            customer_id=customer.id,
            channel="whatsapp",
            account_id="test-ai",
            external_id=str(customer.id),
            is_test_data=True,
        )
        session.add(identity)
        session.flush()
        conversation = Conversation(identity_id=identity.id, is_test_data=True)
        session.add(conversation)
        session.flush()
        message = Message(
            conversation_id=conversation.id,
            direction="inbound",
            body=body,
            is_test_data=True,
        )
        session.add(message)
        session.flush()
        return message.id


@pytest.mark.parametrize("source_test", [True, False])
@pytest.mark.parametrize("conversation_test", [True, False])
@pytest.mark.parametrize("failure", [False, True])
def test_processing_inherits_source_test_flag(
    databases, source_test, conversation_test, failure
):
    runtime, _ = databases
    message_id = inbound(runtime)
    with Session(runtime) as session, session.begin():
        message = session.get(Message, message_id)
        message.is_test_data = source_test
        message.conversation.is_test_data = conversation_test

    ai = (
        MockAIProvider(error=AIProviderError("timeout"))
        if failure
        else MockAIProvider()
    )
    result = process_message(runtime, message_id, ai, EmptyRetriever())
    assert result["status"] == ("failed" if failure else "completed")
    assert result["result"]["outcome"] == (
        "provider_error" if failure else "clarification_required"
    )
    assert result["result"]["requires_review"] is True
    calls = len(ai.calls)
    assert process_message(runtime, message_id, ai, EmptyRetriever()) == result
    assert len(ai.calls) == calls
    with Session(runtime) as session:
        job = session.scalars(select(AIProcessing)).one()
        assert job.source_message_id == message_id
        assert job.is_test_data is source_test
        message = session.get(Message, message_id)
        assert message.is_test_data is source_test
        assert message.conversation.is_test_data is conversation_test


def provider(
    language="en", intent="product_information", confidence=0.95, explicit=None
):
    return MockAIProvider(
        Understanding(
            language=language,
            confidence=confidence,
            explicit_language=explicit,
            intent=intent,
        )
    )


@pytest.mark.parametrize(
    "body,language",
    [
        ("Please explain this fictional sample.", "en"),
        ("මේ පරීක්ෂණ සාම්පලය ගැන කියන්න.", "si"),
        ("இந்த சோதனை மாதிரியைப் பற்றி கூறுங்கள்.", "ta"),
        ("මේ test sample එක ගැන details දෙන්න", "si-en"),
        ("இந்த test sample details சொல்லுங்கள்", "ta-en"),
        ("me test sample eka gana kiyanna puluwanda", "si-Latn"),
    ],
)
def test_multilingual_provider_analysis_and_safe_no_knowledge(
    databases, body, language
):
    runtime, _ = databases
    message = inbound(runtime, body)
    ai = provider(language)
    result = process_message(runtime, message, ai, EmptyRetriever())
    assert result["status"] == "completed"
    assert result["result"]["language"] == language
    assert result["result"]["outcome"] == "insufficient_knowledge"
    assert ai.calls[0][1][-1].text == body
    assert len(ai.calls) == 1
    with Session(runtime) as session:
        job = session.scalars(select(AIProcessing)).one()
        assert job.understanding == {"schema_version": 1, **ai.understanding.model_dump()}
        assert job.outcome == "insufficient_knowledge"
        assert (job.provider, job.model) == (ai.name, ai.model)
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 0
        assert session.scalar(select(func.count()).select_from(Message)) == 1


@pytest.mark.parametrize(
    "preferred,explicit,expected",
    [("ta", None, "ta"), ("ta", "si", "si"), ("invalid", None, "en")],
)
def test_language_preference(databases, preferred, explicit, expected):
    runtime, _ = databases
    message = inbound(runtime, preferred=preferred)
    result = process_message(
        runtime, message, provider(explicit=explicit), EmptyRetriever()
    )
    assert result["result"]["language"] == expected
    with Session(runtime) as session:
        assert (
            session.get(
                Message, message
            ).conversation.identity.customer.preferred_language
            == preferred
        )


@pytest.mark.parametrize(
    "intent",
    [
        "price",
        "availability",
        "order",
        "policy",
        "refund",
        "complaint",
        "sensitive",
        "unsupported",
    ],
)
def test_sensitive_or_unsupported_questions_require_handoff(databases, intent):
    runtime, _ = databases
    retriever = Mock()
    result = process_message(
        runtime, inbound(runtime), provider(intent=intent), retriever
    )
    assert result["result"]["outcome"] == "human_handoff"
    retriever.search.assert_not_called()


def test_low_confidence_asks_clarification(databases):
    runtime, _ = databases
    result = process_message(
        runtime, inbound(runtime), provider("unknown", confidence=0.1), EmptyRetriever()
    )
    assert result["result"]["outcome"] == "clarification_required"


def test_context_is_bounded_relevant_and_not_future_or_internal(databases):
    runtime, _ = databases
    message = inbound(runtime, "LATEST")
    with Session(runtime) as session, session.begin():
        source = session.get(Message, message)
        now = datetime.now(UTC)
        source.created_at = now
        for i in range(12):
            session.add(
                Message(
                    conversation_id=source.conversation_id,
                    direction="inbound",
                    body=f"HISTORY-{i}" + "x" * 1500,
                    created_at=now - timedelta(minutes=20 - i),
                )
            )
        session.add(
            Message(
                conversation_id=source.conversation_id,
                direction="internal",
                body="PRIVATE STAFF NOTE",
                created_at=now - timedelta(seconds=10),
            )
        )
        session.add(
            Message(
                conversation_id=source.conversation_id,
                direction="inbound",
                body="FUTURE",
                created_at=now + timedelta(seconds=10),
            )
        )
        session.add(
            Message(
                conversation_id=source.conversation_id,
                direction="outbound",
                body="UNSENT",
                created_at=now - timedelta(seconds=5),
            )
        )
    inbound(runtime, "OTHER CONVERSATION")
    ai = provider()
    process_message(runtime, message, ai, EmptyRetriever())
    context = ai.calls[0][1]
    assert len(context) == 8 and context[-1].text == "LATEST"
    assert all(len(item.text) <= 1000 for item in context[:-1])
    assert all(item.text.startswith("HISTORY") for item in context[:-1])
    assert context[0].text.startswith("HISTORY-5")


def test_duplicate_concurrent_processing_claim(databases):
    runtime, _ = databases
    message = inbound(runtime)
    ai = provider()
    entered, release = threading.Event(), threading.Event()
    original = ai.analyze

    def slow(context, preferred):
        entered.set()
        assert release.wait(10)
        return original(context, preferred)

    ai.analyze = slow
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(process_message, runtime, message, ai, EmptyRetriever())
        try:
            assert entered.wait(10)
            duplicate = process_message(runtime, message, ai, EmptyRetriever())
            assert duplicate["status"] == "running"
        finally:
            release.set()
        result = first.result(timeout=10)
    assert process_message(runtime, message, ai, EmptyRetriever()) == result
    assert len(ai.calls) == 1


@pytest.mark.parametrize("code", ["timeout", "authentication", "invalid_response"])
def test_provider_failure_is_durable(databases, code):
    runtime, _ = databases
    message = inbound(runtime)
    ai = MockAIProvider(error=AIProviderError(code))
    result = process_message(runtime, message, ai, EmptyRetriever())
    assert result["status"] == "failed" and result["error_code"] == code
    assert result["result"]["outcome"] == "provider_error"
    assert process_message(runtime, message, ai, EmptyRetriever()) == result
    assert len(ai.calls) == 1


@pytest.mark.parametrize("fail_commit", [1, 2])
def test_database_failure_does_not_fake_completion(databases, fail_commit):
    runtime, _ = databases
    message, ai = inbound(runtime), provider()
    calls = 0

    def fail(connection):
        nonlocal calls
        calls += 1
        if calls == fail_commit:
            raise OperationalError("synthetic", {}, Exception("synthetic"))

    event.listen(runtime, "commit", fail)
    try:
        with pytest.raises(OperationalError):
            process_message(runtime, message, ai, EmptyRetriever())
    finally:
        event.remove(runtime, "commit", fail)
    with Session(runtime) as session, session.begin():
        job = session.scalar(select(AIProcessing))
        if fail_commit == 1:
            assert job is None and not ai.calls
        else:
            assert job.status == "running" and job.result is None
            assert job.understanding is None
            job.created_at = session.scalar(select(func.now())) - timedelta(minutes=16)
    if fail_commit == 2:
        result = process_message(runtime, message, ai, EmptyRetriever())
        assert result["status"] == "uncertain" and len(ai.calls) == 1


def knowledge(
    admin, content="FICTIONAL TEST: The sample is blue.", status="approved", vector=None
):
    with Session(admin) as session, session.begin():
        staff = StaffUser(
            email=f"test-{UUID(int=id(content))}@example.invalid",
            display_name="FICTIONAL reviewer",
        )
        # Every isolated schema may contain several documents; reuse the fictional reviewer.
        existing = session.scalar(select(StaffUser))
        if existing:
            staff = existing
        else:
            session.add(staff)
            session.flush()
        doc = KnowledgeDocument(
            title="FICTIONAL TEST SOURCE",
            status=status,
            approved_by=staff.id if status == "approved" else None,
            approved_at=datetime.now(UTC) if status == "approved" else None,
            is_test_data=True,
        )
        session.add(doc)
        session.flush()
        chunk = KnowledgeChunk(
            document_id=doc.id, position=0, content=content, is_test_data=True
        )
        if vector:
            chunk.embedding, chunk.embedding_model, chunk.embedding_hash = (
                vector,
                "fixture-embedding-v1",
                content_hash(content),
            )
        session.add(chunk)
        session.flush()
        return doc.id, chunk.id


def unit_vector(axis=0):
    return [1.0 if i == axis else 0.0 for i in range(DIMENSIONS)]


def grounded_provider(source, language="en"):
    ai = provider(language)
    ai.draft = Draft(
        outcome="answer",
        language=language,
        answer_text=source.content,
        citations=[
            Citation(
                document_id=source.document_id,
                chunk_id=source.chunk_id,
                quote=source.content,
            )
        ],
    )
    return ai


def test_semantic_retrieval_indexing_and_grounded_answer(databases):
    runtime, admin = databases
    body = "FICTIONAL TEST: The sample is blue."
    doc, _ = knowledge(admin, body)
    embedder = MockEmbeddingProvider({body: unit_vector(), "question": unit_vector()})
    assert index_document(admin, doc, embedder) == 1
    knowledge(admin, "FICTIONAL irrelevant red sample.", vector=unit_vector(1))
    knowledge(
        admin, "FICTIONAL unapproved sample.", status="draft", vector=unit_vector()
    )
    retriever = PgvectorRetriever(runtime, embedder)
    sources = retriever.search("question").sources
    assert len(sources) == 1 and sources[0].document_id == str(doc)
    assert sources[0].score == pytest.approx(1.0)
    ai = grounded_provider(sources[0])
    result = process_message(runtime, inbound(runtime, "question"), ai, retriever)
    assert result["result"]["outcome"] == "answer"
    assert result["result"]["citations"][0]["quote"] == body
    assert result["result"]["requires_review"] is True
    with Session(runtime) as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 0


@pytest.mark.parametrize(
    "language,body",
    [("si", "පරීක්ෂණ සාම්පලය නිල් පාටයි."), ("ta", "சோதனை மாதிரி நீல நிறத்தில் உள்ளது.")],
)
def test_native_language_grounded_drafts(databases, language, body):
    runtime, admin = databases
    knowledge(admin, body, vector=unit_vector())
    retriever = PgvectorRetriever(
        runtime, MockEmbeddingProvider({"question": unit_vector()})
    )
    source = retriever.search("question").sources[0]
    result = process_message(
        runtime,
        inbound(runtime, "question"),
        grounded_provider(source, language),
        retriever,
    )
    assert (
        result["result"]["outcome"] == "answer" and body in result["result"]["response"]
    )


def test_missing_or_stale_knowledge_is_not_returned(databases):
    runtime, admin = databases
    embedder = MockEmbeddingProvider({"question": unit_vector()})
    retriever = PgvectorRetriever(runtime, embedder)
    assert not retriever.search("question").sources
    _, chunk_id = knowledge(admin, vector=unit_vector())
    with Session(admin) as session, session.begin():
        session.get(KnowledgeChunk, chunk_id).content = "Changed after embedding"
    assert not retriever.search("question").sources


@pytest.mark.parametrize(
    "defect", ["fabricated_price", "wrong_source", "wrong_language"]
)
def test_invalid_generated_response_rejected(databases, defect):
    runtime, admin = databases
    knowledge(admin, vector=unit_vector())
    retriever = PgvectorRetriever(
        runtime, MockEmbeddingProvider({"question": unit_vector()})
    )
    source = retriever.search("question").sources[0]
    ai = grounded_provider(source)
    if defect == "fabricated_price":
        ai.draft.answer_text += " It costs LKR 999."
    elif defect == "wrong_source":
        ai.draft.citations[0].chunk_id = str(UUID(int=0))
    else:
        ai.draft.language = "ta"
    result = process_message(runtime, inbound(runtime, "question"), ai, retriever)
    assert result["result"]["outcome"] == "provider_error"
    assert "999" not in result["result"]["response"]


def test_approval_revoked_during_generation(databases):
    runtime, admin = databases
    doc, _ = knowledge(admin, vector=unit_vector())
    retriever = PgvectorRetriever(
        runtime, MockEmbeddingProvider({"question": unit_vector()})
    )
    ai = grounded_provider(retriever.search("question").sources[0])
    original = ai.compose

    def revoke(*args):
        with Session(admin) as session, session.begin():
            session.get(KnowledgeDocument, doc).status = "archived"
        return original(*args)

    ai.compose = revoke
    result = process_message(runtime, inbound(runtime, "question"), ai, retriever)
    assert result["result"]["outcome"] == "insufficient_knowledge"


def test_runtime_cannot_write_knowledge_or_approve(databases):
    runtime, _ = databases
    for sql in [
        "UPDATE knowledge_documents SET status='approved'",
        "UPDATE knowledge_chunks SET content='forged'",
        "DELETE FROM ai_processing",
    ]:
        with runtime.connect() as connection, pytest.raises(DBAPIError):
            connection.execute(text(sql))
