"""Fictional signed webhooks and separate runtime connections in disposable schemas."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_whatsapp import payload, signed
from test_whatsapp_postgres import engine, webhook_database  # noqa: F401

from app.core.config import get_settings
from app.integrations.ai import AIProviderError, MockAIProvider
from app.main import app
from app.models.domain import AIProcessing, IntegrationJob, Message, WhatsAppOutbound
from app.services import ai_worker, whatsapp


@pytest.fixture
def queue(webhook_database, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "ai_scheduling_enabled", True)
    return webhook_database


def send():
    return signed(TestClient(app), payload()).status_code


def rows(db, model):
    with Session(db) as session:
        return session.scalars(select(model)).all()


def expire(db):
    with Session(db) as session, session.begin():
        job = session.scalars(select(IntegrationJob)).one()
        job.updated_at = datetime.now(UTC) - timedelta(hours=1)
        for processing in session.scalars(select(AIProcessing)):
            processing.created_at = job.updated_at


def test_flag_and_duplicate(queue, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_scheduling_enabled", False)
    assert send() == 200
    assert not rows(queue, IntegrationJob)
    monkeypatch.setattr(get_settings(), "ai_scheduling_enabled", True)
    assert send() == 200  # Replay cannot retroactively schedule a message.
    assert not rows(queue, IntegrationJob)


def test_enqueue_rollback(queue, monkeypatch):
    original = whatsapp.schedule

    def fail(session, message):
        original(session, message)
        session.flush()
        from sqlalchemy.exc import OperationalError

        raise OperationalError("fixture", {}, Exception())

    monkeypatch.setattr(whatsapp, "schedule", fail)
    assert send() == 503
    assert not rows(queue, Message) and not rows(queue, IntegrationJob)
    monkeypatch.setattr(whatsapp, "schedule", original)
    assert send() == 200
    assert len(rows(queue, IntegrationJob)) == 1


def test_concurrent_worker_and_duplicate(queue, monkeypatch):
    assert send() == send() == 200
    assert not rows(queue, AIProcessing)
    entered, release = Event(), Event()
    original = MockAIProvider.analyze

    def analyze(self, context, preferred):
        entered.set()
        assert release.wait(15)
        return original(self, context, preferred)

    monkeypatch.setattr(MockAIProvider, "analyze", analyze)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(ai_worker.drain, queue, 1)
        try:
            assert entered.wait(15)
            assert ai_worker.drain(queue, 1) == 0
            assert rows(queue, IntegrationJob)[0].status == "running"
        finally:
            release.set()
        assert worker.result() == 1
    (job,) = rows(queue, IntegrationJob)
    assert job.status == "succeeded" and job.attempts == 1
    (processing,) = rows(queue, AIProcessing)
    assert processing.result["requires_review"]
    assert not rows(queue, WhatsAppOutbound)


def test_provider_failure(queue, monkeypatch):
    assert send() == 200

    def fail(*args):
        raise AIProviderError("timeout")

    monkeypatch.setattr(MockAIProvider, "analyze", fail)
    assert ai_worker.drain(queue) == 1
    assert ai_worker.drain(queue) == 0
    assert rows(queue, IntegrationJob)[0].status == "failed"
    assert rows(queue, AIProcessing)[0].error_code == "timeout"


def test_pre_provider_interruption_budget(queue):
    assert send() == 200
    assert ai_worker._claim(queue)[2] == 1
    expire(queue)
    assert ai_worker._claim(queue)[2] == 2
    expire(queue)
    assert ai_worker.drain(queue) == 1
    assert rows(queue, IntegrationJob)[0].status == "failed"
    assert not rows(queue, AIProcessing)


def test_interrupted_provider_is_never_replayed(queue, monkeypatch):
    assert send() == 200
    calls = []

    def interrupt(*args):
        calls.append(1)
        raise RuntimeError("fictional interruption")

    monkeypatch.setattr(MockAIProvider, "analyze", interrupt)
    with pytest.raises(RuntimeError):
        ai_worker.drain(queue)
    expire(queue)
    assert ai_worker.drain(queue) == 1
    assert calls == [1]
    assert rows(queue, IntegrationJob)[0].status == "failed"
    assert rows(queue, AIProcessing)[0].status == "uncertain"


def test_recover_before_provider(queue):
    assert send() == 200
    ai_worker._claim(queue)
    expire(queue)
    assert ai_worker.drain(queue) == 1
    (job,) = rows(queue, IntegrationJob)
    assert (job.status, job.attempts) == ("succeeded", 2)


def test_completed_manual_claim_reconciles_without_replay(queue, monkeypatch):
    assert send() == 200
    _, source, _ = ai_worker._claim(queue)
    result = ai_worker.process_message(
        queue, source, MockAIProvider(), ai_worker.EmptyRetriever()
    )
    assert result["status"] == "completed"
    expire(queue)
    monkeypatch.setattr(
        MockAIProvider, "analyze", lambda *_: pytest.fail("unexpected replay")
    )
    assert ai_worker.drain(queue) == 1
    assert rows(queue, IntegrationJob)[0].status == "succeeded"


def test_worker_guards_and_batch_limit(queue, monkeypatch):
    assert send() == 200
    data = payload()
    data["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = (
        "wamid.fictional.second"
    )
    assert signed(TestClient(app), data).status_code == 200
    for name in (
        "ai_openai_enabled",
        "ai_openai_synthetic_trial",
        "whatsapp_outbound_enabled",
    ):
        with monkeypatch.context() as patch:
            patch.setattr(get_settings(), name, True)
            with pytest.raises(ValueError):
                ai_worker.drain(queue)
    with monkeypatch.context() as patch:
        patch.setattr(get_settings(), "ai_scheduling_enabled", False)
        assert ai_worker.drain(queue) == 0
    assert not rows(queue, AIProcessing)
    assert ai_worker.drain(queue, limit=1) == 1
    assert sorted(job.status for job in rows(queue, IntegrationJob)) == [
        "pending",
        "succeeded",
    ]


def test_expired_worker_cannot_start_provider_after_reclaim(queue, monkeypatch):
    assert send() == 200
    entered, release = Event(), Event()
    original = ai_worker.process_message
    calls = []

    def delayed(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(20)
        return original(*args, **kwargs)

    def analyze(provider, context, preferred):
        calls.append(1)
        assert queue.pool.checkedout() == 0
        return original_analyze(provider, context, preferred)

    original_analyze = MockAIProvider.analyze
    monkeypatch.setattr(MockAIProvider, "analyze", analyze)
    monkeypatch.setattr(ai_worker, "process_message", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(ai_worker.drain, queue, 1)
        try:
            assert entered.wait(20)
            expire(queue)
            assert ai_worker.drain(queue, 1) == 1
        finally:
            release.set()
        assert first.result() == 1
    assert calls == [1]
    (job,) = rows(queue, IntegrationJob)
    assert (job.status, job.attempts) == ("succeeded", 2)


@pytest.fixture
def queue_admin(queue, engine):  # noqa: F811
    from sqlalchemy import create_engine, text

    with queue.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
        assert connection.scalar(text("SELECT current_user")) == "bristo_runtime"
    admin = create_engine(
        engine.url, connect_args={"options": f"-csearch_path={schema}"}
    )
    yield admin
    admin.dispose()


def test_database_boundary(queue, queue_admin):
    from uuid import uuid4

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    with Session(queue_admin) as session, session.begin():
        other = IntegrationJob(integration="other", idempotency_key=str(uuid4()))
        session.add(other)
        session.flush()
        identifier = other.id
    with queue.begin() as connection:
        assert not connection.execute(
            text("SELECT id FROM integration_jobs WHERE id=:id"), {"id": identifier}
        ).all()
        assert (
            connection.execute(
                text("UPDATE integration_jobs SET status='failed' WHERE id=:id"),
                {"id": identifier},
            ).rowcount
            == 0
        )
    for integration, key in (
        ("other", str(uuid4())),
        ("whatsapp_ai_draft", "malformed"),
        ("whatsapp_ai_draft", f"whatsapp_ai_draft:{uuid4()}"),
    ):
        with pytest.raises(DBAPIError), Session(queue) as session, session.begin():
            session.add(IntegrationJob(integration=integration, idempotency_key=key))
            session.flush()
    assert send() == 200
    assert ai_worker.drain(queue) == 1
    with Session(queue_admin) as session:
        assert session.get(IntegrationJob, identifier).status == "pending"


def test_skip_locked_row(queue):
    assert send() == 200
    data = payload()
    data["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = "wamid.locked.second"
    assert signed(TestClient(app), data).status_code == 200
    with Session(queue) as session, session.begin():
        first = session.scalar(
            select(IntegrationJob)
            .order_by(IntegrationJob.created_at, IntegrationJob.id)
            .limit(1)
            .with_for_update()
        )
        claim = ai_worker._claim(queue)
        assert claim[0] != first.id


def test_missing_source(queue, queue_admin):
    from sqlalchemy import delete

    assert send() == 200
    with queue_admin.begin() as connection:
        connection.execute(delete(Message))
    assert ai_worker.drain(queue) == 1
    assert rows(queue, IntegrationJob)[0].failure_reason == "missing_source"
    assert not rows(queue, AIProcessing)


def test_fresh_manual_claim(queue, monkeypatch):
    from app.services.knowledge_retrieval import content_hash

    assert send() == 200
    (message,) = rows(queue, Message)
    with Session(queue) as session, session.begin():
        session.add(
            AIProcessing(
                source_message_id=message.id,
                source_hash=content_hash(message.body),
                provider="mock",
                model="scripted-v1",
                status="running",
            )
        )
    monkeypatch.setattr(
        MockAIProvider, "analyze", lambda *_: pytest.fail("provider replay")
    )
    assert ai_worker.drain(queue) == 1
    assert rows(queue, IntegrationJob)[0].status == "running"


def test_processing_lock_timeout(queue):
    from sqlalchemy.exc import OperationalError

    assert send() == 200

    def crash(*args):
        raise RuntimeError()

    provider = MockAIProvider()
    provider.analyze = crash
    with pytest.raises(RuntimeError):
        ai_worker._run_one(queue, provider)
    expire(queue)
    with Session(queue) as session, session.begin():
        session.scalar(select(AIProcessing).with_for_update())
        with pytest.raises(OperationalError) as error:
            ai_worker._claim(queue)
        assert error.value.orig.sqlstate == "55P03"
    assert rows(queue, IntegrationJob)[0].status == "running"
    assert ai_worker.drain(queue) == 1
    assert rows(queue, AIProcessing)[0].status == "uncertain"


def test_completion_commit_failure_no_replay(queue, monkeypatch):
    from sqlalchemy import event
    from sqlalchemy.exc import OperationalError

    assert send() == 200
    commits = []

    def fail(connection):
        commits.append(1)
        if len(commits) == 4:
            raise OperationalError("fixture", {}, Exception())

    event.listen(queue, "commit", fail)
    try:
        with pytest.raises(OperationalError):
            ai_worker.drain(queue)
    finally:
        event.remove(queue, "commit", fail)
    assert rows(queue, AIProcessing)[0].status == "completed"
    expire(queue)
    monkeypatch.setattr(
        MockAIProvider, "analyze", lambda *_: pytest.fail("provider replay")
    )
    assert ai_worker.drain(queue) == 1
    assert rows(queue, IntegrationJob)[0].status == "succeeded"


def test_two_workers_same_conversation_and_recovery(queue, monkeypatch):
    from app.services.ai_orchestration import eligible_for_review

    assert send() == 200
    entered, release = Event(), Event()
    original = MockAIProvider.analyze

    def analyze(self, context, preferred):
        if not entered.is_set():
            entered.set()
            assert release.wait(25)
        return original(self, context, preferred)

    monkeypatch.setattr(MockAIProvider, "analyze", analyze)
    with ThreadPoolExecutor(max_workers=1) as pool:
        older = pool.submit(ai_worker.drain, queue, 1)
        try:
            assert entered.wait(25)
            data = payload()
            data["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = (
                "wamid.correction"
            )
            assert signed(TestClient(app), data).status_code == 200
            assert ai_worker.drain(queue, 1) == 1
        finally:
            release.set()
        assert older.result() == 1
    with Session(queue) as session, session.begin():
        old, new = session.scalars(
            select(AIProcessing).order_by(AIProcessing.created_at)
        ).all()
        assert not eligible_for_review(session, old)
        assert eligible_for_review(session, new)
        # Simulate lost queue completion while keeping the durable AI result.
        job = session.scalar(
            select(IntegrationJob).where(
                IntegrationJob.idempotency_key.endswith(str(old.source_message_id))
            )
        )
        job.status = "running"
        job.updated_at = datetime.now(UTC) - timedelta(hours=1)
    assert ai_worker.drain(queue, 1) == 1
    with Session(queue) as session, session.begin():
        old = session.scalar(
            select(AIProcessing).where(AIProcessing.error_code == "superseded")
        )
        assert not eligible_for_review(session, old)
