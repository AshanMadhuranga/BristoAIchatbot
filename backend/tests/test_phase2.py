import os
import uuid
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations.storage import LocalStorage
from app.main import app
from app.models.base import Base
from app.models.domain import (
    Conversation,
    Customer,
    CustomerChannelIdentity,
    Message,
    Product,
    StorageObject,
    SupportTicket,
)
from app.services.domain import ProductInput, transition
from app.services.seed import seed
from app.services.storage import StorageService, validate_upload


@pytest.fixture(scope="module")
def engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required for PostgreSQL integration tests")
    parsed = make_url(url)
    assert (
        parsed.host in {"localhost", "127.0.0.1"}
        and parsed.database == "bristo_phase2_test"
    )
    engine = create_engine(url)
    previous = os.environ.get("DATABASE_URL")
    previous_migration = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    os.environ["MIGRATION_DATABASE_URL"] = url
    get_settings.cache_clear()
    config = Config("alembic.ini")
    try:
        command.upgrade(config, "head")
        command.check(config)
    finally:
        for name, value in (
            ("DATABASE_URL", previous),
            ("MIGRATION_DATABASE_URL", previous_migration),
        ):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()


def graph(session):
    customer = Customer(display_name="FICTIONAL TEST", is_test_data=True)
    session.add(customer)
    session.flush()
    identity = CustomerChannelIdentity(
        customer_id=customer.id,
        channel="website",
        account_id="test",
        external_id=str(uuid.uuid4()),
    )
    session.add(identity)
    session.flush()
    conversation = Conversation(identity_id=identity.id)
    session.add(conversation)
    session.flush()
    return customer, identity, conversation


def test_schema_migration(engine):
    inspector = inspect(engine)
    assert set(Base.metadata.tables) <= set(inspector.get_table_names())
    assert inspector.get_foreign_keys("support_tickets")
    assert inspector.get_unique_constraints("customer_channel_identities")
    assert inspector.get_indexes("messages")
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT extversion FROM pg_extension WHERE extname='vector'")
        ).scalar()


def test_relationships_and_message_persistence(session):
    customer, _identity, conversation = graph(session)
    session.add(
        Message(
            conversation_id=conversation.id, direction="inbound", body="FICTIONAL TEST"
        )
    )
    session.flush()
    session.expire_all()
    stored = customer.identities[0].conversations[0].messages[0]
    assert stored.body == "FICTIONAL TEST" and stored.provider_timestamp is None
    assert conversation.identity.customer.id == customer.id


def test_identity_uniqueness(session):
    customer, identity, _ = graph(session)
    session.add(
        CustomerChannelIdentity(
            customer_id=customer.id,
            channel=identity.channel,
            account_id=identity.account_id,
            external_id=identity.external_id,
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()


def test_message_idempotency_across_conversations(session):
    _, _, first = graph(session)
    _, _, second = graph(session)
    for conversation in (first, second):
        session.add(
            Message(
                conversation_id=conversation.id,
                direction="inbound",
                body="TEST",
                provider_scope="test-account",
                external_id="duplicate",
            )
        )
    with pytest.raises(IntegrityError):
        session.flush()


def test_ticket_foreign_key(session):
    session.add(SupportTicket(conversation_id=uuid.uuid4(), subject="TEST"))
    with pytest.raises(IntegrityError):
        session.flush()


def test_product_database_constraint(session):
    session.add(Product(sku="TEST-negative", name="TEST", price=Decimal(-1)))
    with pytest.raises(IntegrityError):
        session.flush()


def test_product_validation_and_transition():
    with pytest.raises(ValidationError):
        ProductInput(sku="BAD SPACE", name="test", price="-1")
    with pytest.raises(ValidationError):
        ProductInput(sku="TEST", name="test", price="1.001")
    assert ProductInput(sku="TEST", name="test", price="2.50").price == Decimal("2.50")
    ticket = SupportTicket(status="open")
    with pytest.raises(ValueError):
        transition(ticket, "closed")
    transition(ticket, "assigned")
    assert ticket.status == "assigned"


@pytest.mark.parametrize(
    "name,mime,purpose,data",
    [
        ("../escape", "text/plain", "knowledge", b"ok"),
        ("bad.txt", "text/plain", "knowledge", b""),
        ("bad.png", "image/png", "product_image", b"not image"),
        ("bad.html", "text/html", "knowledge", b"<script>"),
        ("bad.txt", "text/plain", "complaint", b"\x00"),
        ("large.txt", "text/plain", "knowledge", b"a" * 11),
    ],
)
def test_invalid_storage_upload(name, mime, purpose, data):
    with pytest.raises(ValueError):
        validate_upload(name, mime, purpose, data, 10)


def test_private_storage(session, tmp_path):
    service = StorageService(session, LocalStorage(tmp_path))
    record = service.upload(
        "owner", "test.txt", "text/plain", "complaint", b"FICTIONAL TEST", 100
    )
    assert service.retrieve("owner", record.id)[1] == b"FICTIONAL TEST"
    with pytest.raises(LookupError):
        service.retrieve("other", record.id)
    with pytest.raises(LookupError):
        service.delete("other", record.id)
    service.delete("owner", record.id)
    with pytest.raises(LookupError):
        service.retrieve("owner", record.id)
    assert not list(tmp_path.iterdir())
    assert session.get(StorageObject, record.id).deleted_at is not None


def test_path_traversal(tmp_path):
    with pytest.raises(ValueError):
        LocalStorage(tmp_path).read("../secret")


def test_seed_idempotency(engine):
    with Session(engine) as session:
        seed(session)
        before = session.scalar(select(func.count()).select_from(Customer))
        seed(session)
        assert session.scalar(select(func.count()).select_from(Customer)) == before == 3
        assert all(session.scalars(select(Customer.is_test_data)))


def test_api_access_boundary(monkeypatch):
    client = TestClient(app)
    monkeypatch.setenv("DEV_API_ENABLED", "false")
    get_settings.cache_clear()
    assert client.get("/api/v1/dev/records/customers").status_code == 404
    token = "x" * 40
    monkeypatch.setenv("DEV_API_ENABLED", "true")
    monkeypatch.setenv("DEV_API_TOKEN", token)
    get_settings.cache_clear()
    assert client.get("/api/v1/dev/files/" + str(uuid.uuid4())).status_code == 401
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    assert (
        client.get(
            "/api/v1/dev/records/customers",
            headers={"Authorization": "Bearer " + token},
        ).status_code
        == 404
    )
    get_settings.cache_clear()


def test_authenticated_file_api(session, tmp_path, monkeypatch):
    from app.core.database import get_session

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEV_API_ENABLED", "true")
    monkeypatch.setenv("DEV_API_TOKEN", "t" * 40)
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    app.dependency_overrides[get_session] = lambda: session
    try:
        client = TestClient(app)
        headers = {"Authorization": "Bearer " + "t" * 40, "Content-Type": "text/plain"}
        response = client.post(
            "/api/v1/dev/files?filename=test.txt&purpose=complaint",
            content=b"FICTIONAL TEST",
            headers=headers,
        )
        assert response.status_code == 201
        path = "/api/v1/dev/files/" + response.json()["id"]
        assert client.get(path).status_code == 401
        downloaded = client.get(path, headers=headers)
        assert downloaded.content == b"FICTIONAL TEST"
        assert downloaded.headers["cache-control"] == "no-store"
        assert client.delete(path, headers=headers).status_code == 204
        assert client.get(path, headers=headers).status_code == 404
        assert (
            client.post(
                "/api/v1/dev/files?filename=bad.png&purpose=product_image",
                content=b"not image",
                headers={**headers, "Content-Type": "image/png"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/dev/records/customers?limit=101", headers=headers
            ).status_code
            == 422
        )
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
