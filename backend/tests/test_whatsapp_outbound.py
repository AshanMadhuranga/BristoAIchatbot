"""No real Meta requests: all provider traffic uses MockTransport."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session
from test_whatsapp import payload, signed
from test_whatsapp_postgres import engine, webhook_database  # noqa: F401

from app.core.config import Settings, get_settings
from app.integrations.storage import LocalStorage
from app.integrations.whatsapp_cloud import WhatsAppCloud
from app.main import app
from app.models.domain import Conversation, Message, WhatsAppOutbound, WhatsAppReceipt
from app.services.storage import StorageService
from app.services.whatsapp_outbound import enqueue, run_once


def settings():
    return Settings(
        _env_file=None,
        whatsapp_outbound_enabled=True,
        whatsapp_access_token="fictional-token",
        meta_graph_api_version="v23.0",
        whatsapp_phone_number_id="2000",
        whatsapp_test_recipients=["94000000000"],
    )


@pytest.mark.parametrize(
    "status,data,outcome",
    [
        (200, {"messages": [{"id": "wamid.outbound"}]}, "sent"),
        (401, {"error": {"code": 190, "message": "private"}}, "failed"),
        (403, {"error": {"code": 10}}, "failed"),
        (400, {"error": {"code": 131047}}, "failed"),
        (429, {"error": {"code": 130429}}, "retry"),
        (400, {"error": {"code": 131056}}, "retry"),
        (500, {"error": {"code": 131000}}, "uncertain"),
        (200, {}, "uncertain"),
        (200, [], "uncertain"),
    ],
)
def test_cloud_response_classification(status, data, outcome):
    def handler(request):
        assert str(request.url) == "https://graph.facebook.com/v23.0/2000/messages"
        assert request.headers["authorization"] == "Bearer fictional-token"
        assert b'"biz_opaque_callback_data":"test-id"' in request.content
        return httpx.Response(status, json=data, headers={"Retry-After": "120"})

    result = WhatsAppCloud(settings(), httpx.MockTransport(handler)).send_text(
        "2000", "94000000000", "FICTIONAL TEXT", "test-id"
    )
    assert result.outcome == outcome
    assert "private" not in repr(result) and "fictional-token" not in repr(result)
    if outcome == "retry":
        assert result.retry_after == 120


@pytest.mark.parametrize(
    "error,outcome",
    [
        (httpx.ConnectTimeout, "retry"),
        (httpx.ConnectError, "retry"),
        (httpx.ReadTimeout, "uncertain"),
        (httpx.WriteTimeout, "uncertain"),
        (httpx.RemoteProtocolError, "uncertain"),
    ],
)
def test_cloud_network_failures(error, outcome):
    def handler(request):
        raise error("sensitive provider diagnostic", request=request)

    result = WhatsAppCloud(settings(), httpx.MockTransport(handler)).send_text(
        "2000", "94000000000", "TEST", "test-id"
    )
    assert result.outcome == outcome
    assert "sensitive" not in repr(result)


def test_cloud_disabled_and_recipient_guard():
    handler = Mock()
    config = settings()
    config.whatsapp_outbound_enabled = False
    client = WhatsAppCloud(config, httpx.MockTransport(handler))
    assert client.send_text("2000", "94000000000", "TEST", "id").outcome == "failed"
    config.whatsapp_outbound_enabled = True
    assert client.send_text("2000", "94000000001", "TEST", "id").outcome == "failed"
    handler.assert_not_called()


@pytest.fixture
def outbound_db(webhook_database, monkeypatch):  # noqa: F811
    monkeypatch.setenv("WHATSAPP_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("WHATSAPP_TEST_RECIPIENTS", '["94000000000"]')
    get_settings.cache_clear()
    assert signed(TestClient(app), payload()).status_code == 200
    yield webhook_database
    get_settings.cache_clear()


def queue(database, key="test-key"):
    with Session(database) as session, session.begin():
        conversation = session.scalar(select(Conversation.id))
        job = enqueue(session, conversation, "FICTIONAL OUTBOUND", key)
        return job.id


def snapshot(database, identifier):
    with Session(database) as session:
        job = session.get(WhatsAppOutbound, identifier)
        return job.state, job.attempts, job.message.external_id


def cloud(handler):
    return WhatsAppCloud(settings(), httpx.MockTransport(handler))


def status_payload(identifier="wamid.outbound", state="delivered", callback=None):
    data = payload()
    value = data["entry"][0]["changes"][0]["value"]
    value.pop("messages")
    value["statuses"] = [
        {
            "id": identifier,
            "recipient_id": "94000000000",
            "timestamp": "1700000000",
            "status": state,
        }
    ]
    if callback:
        value["statuses"][0]["biz_opaque_callback_data"] = str(callback)
    return data


def test_queue_idempotency_and_rollback(outbound_db):
    identifier = queue(outbound_db)
    assert queue(outbound_db) == identifier
    with Session(outbound_db) as session, pytest.raises(ValueError), session.begin():
        enqueue(
            session, session.scalar(select(Conversation.id)), "DIFFERENT", "test-key"
        )
    with Session(outbound_db) as session, pytest.raises(RuntimeError), session.begin():
        enqueue(
            session, session.scalar(select(Conversation.id)), "TEST", "rollback-key"
        )
        raise RuntimeError("injected")
    with Session(outbound_db) as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 1
        assert session.scalar(select(func.count()).select_from(Message)) == 2


def test_success_no_resend_and_status_order(outbound_db):
    identifier = queue(outbound_db)
    handler = Mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.outbound"}]})
    )
    client = cloud(handler)
    assert run_once(outbound_db, client)
    assert not run_once(outbound_db, client)
    assert snapshot(outbound_db, identifier) == ("sent", 1, "wamid.outbound")
    for state in ["read", "read", "delivered", "sent", "failed"]:
        assert signed(TestClient(app), status_payload(state=state)).status_code == 200
    assert snapshot(outbound_db, identifier)[0] == "read"
    assert handler.call_count == 1
    with Session(outbound_db) as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppReceipt)) == 4


def test_status_arrives_before_send_result(outbound_db):
    identifier = queue(outbound_db)

    def handler(request):
        assert (
            signed(TestClient(app), status_payload(callback=identifier)).status_code
            == 200
        )
        return httpx.Response(200, json={"messages": [{"id": "wamid.outbound"}]})

    assert run_once(outbound_db, cloud(handler))
    assert snapshot(outbound_db, identifier)[0] == "delivered"


def test_unmatched_status_reconciles_on_result(outbound_db):
    identifier = queue(outbound_db)
    assert signed(TestClient(app), status_payload()).status_code == 200
    assert run_once(
        outbound_db,
        cloud(
            lambda request: httpx.Response(
                200, json={"messages": [{"id": "wamid.outbound"}]}
            )
        ),
    )
    assert snapshot(outbound_db, identifier)[0] == "delivered"


def test_uncertain_timeout_not_retried_then_callback_resolves(outbound_db):
    identifier = queue(outbound_db)

    def handler(request):
        raise httpx.ReadTimeout("unknown", request=request)

    client = cloud(handler)
    assert run_once(outbound_db, client)
    assert snapshot(outbound_db, identifier)[0] == "uncertain"
    assert not run_once(outbound_db, client)
    assert (
        signed(TestClient(app), status_payload(callback=identifier)).status_code == 200
    )
    assert snapshot(outbound_db, identifier) == ("delivered", 1, "wamid.outbound")


def test_rate_limit_backoff_and_retry_cap(outbound_db):
    identifier = queue(outbound_db)
    handler = Mock(return_value=httpx.Response(429, json={"error": {"code": 130429}}))
    client = cloud(handler)
    for attempt in range(5):
        assert run_once(outbound_db, client)
        assert not run_once(outbound_db, client)
        with Session(outbound_db) as session, session.begin():
            job = session.get(WhatsAppOutbound, identifier)
            if attempt < 4:
                assert job.state == "pending"
                assert job.available_at > datetime.now(UTC)
                job.available_at = session.scalar(select(func.now())) - timedelta(
                    seconds=1
                )
    assert snapshot(outbound_db, identifier) == ("failed", 5, None)
    assert handler.call_count == 5


def test_concurrent_workers_send_once(outbound_db):
    identifier = queue(outbound_db)
    entered, release = threading.Event(), threading.Event()

    def handler(request):
        entered.set()
        assert release.wait(10)
        return httpx.Response(200, json={"messages": [{"id": "wamid.outbound"}]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_once, outbound_db, cloud(handler))
        try:
            assert entered.wait(10)
            assert not run_once(outbound_db, cloud(handler))
        finally:
            release.set()
        assert first.result(timeout=10)
    assert snapshot(outbound_db, identifier) == ("sent", 1, "wamid.outbound")


def test_result_commit_failure_never_resends(outbound_db):
    identifier = queue(outbound_db)
    commits = 0

    def fail_result(connection):
        nonlocal commits
        commits += 1
        if commits == 2:
            raise OperationalError("synthetic", {}, Exception("synthetic"))

    handler = Mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.outbound"}]})
    )
    event.listen(outbound_db, "commit", fail_result)
    try:
        with pytest.raises(OperationalError):
            run_once(outbound_db, cloud(handler))
    finally:
        event.remove(outbound_db, "commit", fail_result)
    assert snapshot(outbound_db, identifier) == ("sending", 1, None)
    with Session(outbound_db) as session, session.begin():
        session.get(WhatsAppOutbound, identifier).claimed_at = datetime.now(
            UTC
        ) - timedelta(minutes=6)
    assert not run_once(outbound_db, cloud(handler))
    assert snapshot(outbound_db, identifier)[0] == "uncertain"
    assert handler.call_count == 1


def test_claim_rollback_prevents_send(outbound_db):
    identifier = queue(outbound_db)

    def fail(connection):
        raise OperationalError("synthetic", {}, Exception("synthetic"))

    client = Mock()
    event.listen(outbound_db, "commit", fail)
    try:
        with pytest.raises(OperationalError):
            run_once(outbound_db, client)
    finally:
        event.remove(outbound_db, "commit", fail)
    client.send_text.assert_not_called()
    assert snapshot(outbound_db, identifier) == ("pending", 0, None)


def test_wrong_recipient_callback_cannot_correlate(outbound_db):
    identifier = queue(outbound_db)
    with Session(outbound_db) as session, session.begin():
        job = session.get(WhatsAppOutbound, identifier)
        job.state, job.attempts = "uncertain", 1
    data = status_payload(callback=identifier)
    data["entry"][0]["changes"][0]["value"]["statuses"][0]["recipient_id"] = (
        "94000000001"
    )
    assert signed(TestClient(app), data).status_code == 200
    assert snapshot(outbound_db, identifier)[0] == "uncertain"


def test_runtime_permissions_and_startup(outbound_db):
    with outbound_db.connect() as connection:
        assert connection.scalar(text("SELECT current_user")) == "bristo_runtime"
        flags = connection.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls FROM pg_roles WHERE rolname=current_user"
            )
        ).one()
        assert not any(flags)
    for sql in [
        "CREATE TABLE forbidden (id int)",
        "CREATE SCHEMA forbidden",
        "CREATE TEMP TABLE forbidden (id int)",
        "DELETE FROM messages",
        "UPDATE audit_logs SET action='forbidden'",
        "SELECT * FROM staff_users",
        "ALTER TABLE messages ADD COLUMN forbidden int",
    ]:
        with outbound_db.connect() as connection, pytest.raises(DBAPIError):
            connection.execute(text(sql))
    assert TestClient(app).get("/api/v1/health").status_code == 200


def test_runtime_storage_and_audit_insert(outbound_db, tmp_path):
    with Session(outbound_db) as session:
        storage = StorageService(session, LocalStorage(tmp_path))
        record = storage.upload(
            "synthetic-operator",
            "test.txt",
            "text/plain",
            "complaint",
            b"FICTIONAL",
            100,
        )
        assert storage.retrieve("synthetic-operator", record.id)[1] == b"FICTIONAL"
        storage.delete("synthetic-operator", record.id)


def test_concurrent_enqueue_is_idempotent(outbound_db):
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait(timeout=10)
        return queue(outbound_db)

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: worker(), range(4)))
    assert len(set(ids)) == 1


def test_status_failure_rolls_back_inbox_and_message(outbound_db):
    identifier = queue(outbound_db)
    assert run_once(
        outbound_db,
        cloud(
            lambda request: httpx.Response(
                200, json={"messages": [{"id": "wamid.outbound"}]}
            )
        ),
    )

    def fail(connection):
        raise OperationalError("synthetic", {}, Exception("synthetic"))

    event.listen(outbound_db, "commit", fail)
    try:
        assert signed(TestClient(app), status_payload()).status_code == 503
    finally:
        event.remove(outbound_db, "commit", fail)
    assert snapshot(outbound_db, identifier)[0] == "sent"
    with Session(outbound_db) as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppReceipt)) == 0
    assert signed(TestClient(app), status_payload()).status_code == 200
    assert snapshot(outbound_db, identifier)[0] == "delivered"
