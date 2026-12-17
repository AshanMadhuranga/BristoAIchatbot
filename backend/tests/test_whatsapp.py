"""Synthetic webhook fixtures only; never contact Meta or a customer."""

import copy
import hashlib
import hmac
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.main import app
from app.models.base import Base
from app.models.domain import Conversation, Customer, CustomerChannelIdentity, Message
from app.services import whatsapp as service

PATH = "/api/v1/webhooks/whatsapp"
SECRET = "fictional-unit-test-secret"


def payload():
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1000",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": "2000"},
                            "messages": [
                                {
                                    "id": "wamid.fictional.1",
                                    "from": "94000000000",
                                    "timestamp": "1700000000",
                                    "type": "text",
                                    "text": {"body": "FICTIONAL TEST සිංහල தமிழ்"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def signed(client, data):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(
        PATH,
        content=raw,
        headers={
            "X-Hub-Signature-256": "sha256=" + signature,
            "Content-Type": "application/json",
        },
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "fictional-test-token")
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "2000")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    get_settings.cache_clear()
    yield TestClient(app)
    get_settings.cache_clear()


@pytest.fixture
def database(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(service, "get_engine", lambda: engine)
    # SQLite verifies persistence/rollback only, not PostgreSQL concurrency semantics.
    monkeypatch.setattr(service, "lock_accounts", Mock())
    yield engine
    engine.dispose()


def counts(engine):
    with Session(engine) as session:
        return [
            session.scalar(select(func.count()).select_from(model))
            for model in (Customer, CustomerChannelIdentity, Conversation, Message)
        ]


@pytest.mark.parametrize(
    "params,code",
    [
        (
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "fictional-test-token",
                "hub.challenge": "12345",
            },
            200,
        ),
        (
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong",
                "hub.challenge": "12345",
            },
            403,
        ),
        (
            {
                "hub.mode": "wrong",
                "hub.verify_token": "fictional-test-token",
                "hub.challenge": "12345",
            },
            403,
        ),
        ({}, 422),
    ],
)
def test_verification(client, params, code):
    response = client.get(PATH, params=params)
    assert response.status_code == code
    if code == 200:
        assert response.text == "12345"
        assert response.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize("signature", [None, "sha256=" + "0" * 64, "bad", "sha256=é"])
def test_invalid_signature(client, monkeypatch, signature):
    processor = Mock()
    monkeypatch.setattr("app.api.whatsapp.process_messages", processor)
    headers = {} if signature is None else {"X-Hub-Signature-256": signature}
    if signature == "sha256=é":
        headers = {b"X-Hub-Signature-256": signature.encode()}
    assert client.post(PATH, content=b"{}", headers=headers).status_code == 403
    processor.assert_not_called()


def test_text_duplicate_and_reuse(client, database):
    data = payload()
    assert signed(client, data).status_code == 200
    data["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"] = "1"
    assert signed(client, data).status_code == 200
    with Session(database) as session:
        stored = session.scalars(select(Message)).one()
        assert stored.provider_timestamp.isoformat().startswith("2023-11-14T22:13:20")
        assert stored.created_at > stored.provider_timestamp
    assert counts(database) == [1, 1, 1, 1]
    data["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = "wamid.fictional.2"
    assert signed(client, data).status_code == 200
    assert counts(database) == [1, 1, 1, 2]
    with Session(database) as session:
        assert session.scalar(select(Message)).body == "FICTIONAL TEST සිංහල தமிழ்"
        assert session.scalar(select(Message)).provider_scope == "whatsapp:2000"


def test_status_only(client, database):
    data = payload()
    value = data["entry"][0]["changes"][0]["value"]
    del value["messages"]
    value["statuses"] = [
        {
            "id": "wamid.fictional.1",
            "status": "read",
            "timestamp": "1700000000",
            "recipient_id": "94000000000",
        }
    ]
    assert signed(client, data).status_code == 200
    assert counts(database) == [0, 0, 0, 0]


def test_unsupported(client, database):
    data = payload()
    message = data["entry"][0]["changes"][0]["value"]["messages"][0]
    message["type"] = "image"
    del message["text"]
    assert signed(client, data).status_code == 200
    assert signed(client, data).status_code == 200
    with Session(database) as session:
        assert (
            session.scalar(select(Message)).body
            == "[Unsupported WhatsApp message: image]"
        )
    assert counts(database) == [1, 1, 1, 1]


@pytest.mark.parametrize(
    "data", [b"{", b"null", b"{}", b'{"object":"other","entry":[]}']
)
def test_invalid_payload(client, data):
    assert signed(client, data).status_code == 400


def test_invalid_text_and_wrong_account(client):
    data = payload()
    value = data["entry"][0]["changes"][0]["value"]
    del value["messages"][0]["text"]
    assert signed(client, data).status_code == 400
    value["messages"] = []
    value["metadata"]["phone_number_id"] = "9999"
    assert signed(client, data).status_code == 403


def test_failure_rolls_back_batch_then_retry(client, database, monkeypatch):
    data = payload()
    messages = data["entry"][0]["changes"][0]["value"]["messages"]
    second = copy.deepcopy(messages[0])
    second["id"] = "wamid.fictional.2"
    messages.append(second)
    original = service.persist_message

    def fail_second(session, message):
        if message.external_id.endswith(".2"):
            raise OperationalError("private SQL", {}, Exception("private data"))
        original(session, message)

    monkeypatch.setattr(service, "persist_message", fail_second)
    response = signed(client, data)
    assert response.status_code == 503
    assert "private" not in response.text
    assert counts(database) == [0, 0, 0, 0]
    monkeypatch.setattr(service, "persist_message", original)
    assert signed(client, data).status_code == 200
    assert counts(database) == [1, 1, 1, 2]


def test_commit_failure(client, database, monkeypatch):
    from sqlalchemy import event

    def fail_commit(session):
        raise OperationalError("private", {}, Exception("private"))

    event.listen(Session, "before_commit", fail_commit)
    try:
        assert signed(client, payload()).status_code == 503
        assert counts(database) == [0, 0, 0, 0]
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert signed(client, payload()).status_code == 200


def test_size_limit(client):
    assert client.post(PATH, content=b"x" * (1024 * 1024 + 1)).status_code == 413


@pytest.mark.parametrize(
    "name", ["META_APP_SECRET", "WHATSAPP_PHONE_NUMBER_ID", "DATABASE_URL"]
)
def test_unconfigured_receiver(client, monkeypatch, name):
    monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    assert signed(client, payload()).status_code == 503


def test_verification_validation_does_not_echo_token(client):
    token = "sensitive" * 100
    response = client.get(
        PATH,
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": token,
            "hub.challenge": "12345",
        },
    )
    assert response.status_code == 422
    assert "sensitive" not in response.text


def test_verification_query_removed_before_response_logging():
    import asyncio

    from app.core.webhook_privacy import WebhookQueryPrivacy

    scope = {"type": "http", "path": PATH, "query_string": b"hub.verify_token=private"}

    async def inner(scope, receive, send):
        assert scope["query_string"]  # Handler can still verify the token.
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def output(message):
        assert scope["query_string"] == b""  # Server sees no query when it logs.

    asyncio.run(WebhookQueryPrivacy(inner)(scope, None, output))


@pytest.mark.parametrize(
    "stamp,expected", [(None, 200), ("invalid", 400), ("9" * 20, 400)]
)
def test_missing_or_invalid_inbound_timestamp(client, database, stamp, expected):
    data = payload()
    message = data["entry"][0]["changes"][0]["value"]["messages"][0]
    if stamp is None:
        del message["timestamp"]
    else:
        message["timestamp"] = stamp
    assert signed(client, data).status_code == expected
    with Session(database) as session:
        rows = session.scalars(select(Message)).all()
        if expected == 200:
            assert len(rows) == 1 and rows[0].provider_timestamp is None
        else:
            assert rows == []
