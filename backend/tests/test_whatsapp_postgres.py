"""Run with the existing guarded tests/run_postgres.py runner."""

import copy
import os
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_phase2 import engine, session  # noqa: F401 -- reuse guarded DB fixtures
from test_whatsapp import PATH, SECRET, payload, signed

from app.core.config import get_settings
from app.integrations.whatsapp import ReceivedMessage
from app.main import app
from app.models.base import Base
from app.models.domain import Conversation, Customer, CustomerChannelIdentity, Message
from app.repositories.whatsapp import lock_accounts, persist_message
from app.services import whatsapp as service
from app.services.provision_runtime import grant_runtime


def test_postgres_receiver_reuse_and_deduplication(session):  # noqa: F811
    account = str(uuid.uuid4().int)
    incoming = ReceivedMessage(account, "wamid.test", "94000000000", "FICTIONAL TEST")
    lock_accounts(session, {account})
    persist_message(session, incoming)
    persist_message(session, incoming)
    assert (
        session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.provider_scope == "whatsapp:" + account)
        )
        == 1
    )


def test_postgres_competing_worker_times_out_then_retries(engine):  # noqa: F811
    account = str(uuid.uuid4().int)

    def competing_worker():
        with Session(engine) as other, other.begin():
            lock_accounts(other, {account})

    with Session(engine) as first, first.begin():
        lock_accounts(first, {account})
        with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(OperationalError):
            pool.submit(competing_worker).result(timeout=10)
    competing_worker()


@pytest.fixture
def webhook_database(engine, monkeypatch):  # noqa: F811
    # Per-test schema in the guarded test database: never touch existing rows.
    schema = "webhook_test_" + uuid.uuid4().hex
    assert engine.url.database == "bristo_phase2_test"
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = create_engine(
        engine.url, connect_args={"options": f"-csearch_path={schema}"}
    )
    try:
        Base.metadata.create_all(isolated)
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "knowledge_revision",
            "migrations/versions/f420a9b713ce_knowledge_lifecycle.py",
        )
        revision = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(revision)
        with isolated.raw_connection() as wrapper:
            revision.install_guards(wrapper.driver_connection, schema)
            variant_spec = importlib.util.spec_from_file_location(
                "variant_revision",
                "migrations/versions/a643ff02b17d_product_retrieval.py",
            )
            variant_revision = importlib.util.module_from_spec(variant_spec)
            variant_spec.loader.exec_module(variant_revision)
            variant_revision.install_guards(wrapper.driver_connection, schema)
            discovery_spec = importlib.util.spec_from_file_location(
                "discovery_revision",
                "migrations/versions/d64b218af903_conversation_discovery.py",
            )
            discovery_revision = importlib.util.module_from_spec(discovery_spec)
            discovery_spec.loader.exec_module(discovery_revision)
            discovery_revision.install_guards(wrapper.driver_connection, schema)
            integrity_spec = importlib.util.spec_from_file_location(
                "discovery_integrity_revision",
                "migrations/versions/e17c6a42b905_discovery_integrity.py",
            )
            integrity_revision = importlib.util.module_from_spec(integrity_spec)
            integrity_spec.loader.exec_module(integrity_revision)
            integrity_revision.install_guards(wrapper.driver_connection, schema)
            claim_spec = importlib.util.spec_from_file_location(
                "processing_context_revision",
                "migrations/versions/f29b7c103ae6_processing_context.py",
            )
            claim_revision = importlib.util.module_from_spec(claim_spec)
            claim_spec.loader.exec_module(claim_revision)
            claim_revision.install_guards(wrapper.driver_connection, schema)
            coverage_spec = importlib.util.spec_from_file_location(
                "coverage_revision",
                "migrations/versions/a31d8e20c647_requested_fact_coverage.py",
            )
            coverage_revision = importlib.util.module_from_spec(coverage_spec)
            coverage_spec.loader.exec_module(coverage_revision)
            coverage_revision.install_contract(wrapper.driver_connection, schema)
            wrapper.driver_connection.commit()
        runtime_url = os.environ.get("TEST_RUNTIME_DATABASE_URL")
        if runtime_url:
            with isolated.raw_connection() as wrapper:
                grant_runtime(wrapper.driver_connection, schema)
                wrapper.driver_connection.commit()
            isolated.dispose()
            isolated = create_engine(
                make_url(runtime_url),
                hide_parameters=True,
                connect_args={"options": f"-csearch_path={schema}"},
            )
        monkeypatch.setattr(service, "get_engine", lambda: isolated)
        monkeypatch.setenv("META_APP_SECRET", SECRET)
        monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "fictional-test-token")
        monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "2000")
        monkeypatch.setenv(
            "DATABASE_URL", engine.url.render_as_string(hide_password=False)
        )
        get_settings.cache_clear()
        yield isolated
    finally:
        isolated.dispose()
        get_settings.cache_clear()
        # Only this generated schema, whose name cannot contain SQL metacharacters.
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def graph_counts(database):
    with Session(database) as connection:
        return [
            connection.scalar(select(func.count()).select_from(model))
            for model in (Customer, CustomerChannelIdentity, Conversation, Message)
        ]


def test_postgres_http_get_post_and_concurrent_duplicates(webhook_database):
    # Exercise real loopback HTTP, not only ASGI TestClient. Bind an ephemeral port.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="error")
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert server.started
            base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            with httpx.Client(base_url=base_url, timeout=10) as client:
                response = client.get(
                    PATH,
                    params={
                        "hub.mode": "subscribe",
                        "hub.verify_token": "fictional-test-token",
                        "hub.challenge": "12345",
                    },
                )
                assert response.status_code == 200 and response.text == "12345"
            barrier = threading.Barrier(6)

            def send(index):
                data = payload()
                # Three unique messages, each delivered twice, including first contact.
                data["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = (
                    f"wamid.test.{index % 3}"
                )
                with httpx.Client(base_url=base_url, timeout=10) as client:
                    barrier.wait(timeout=10)
                    return signed(client, data).status_code

            with ThreadPoolExecutor(max_workers=6) as pool:
                assert list(pool.map(send, range(6))) == [200] * 6
            assert graph_counts(webhook_database) == [1, 1, 1, 3]
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_postgres_http_write_failure_rolls_back_and_retries(
    webhook_database, monkeypatch
):
    data = payload()
    messages = data["entry"][0]["changes"][0]["value"]["messages"]
    second = copy.deepcopy(messages[0])
    second["id"] = "wamid.fictional.2"
    messages.append(second)
    original = service.persist_message

    def fail_second(connection, message):
        original(connection, message)
        if message.external_id.endswith(".2"):
            connection.execute(
                text("SELECT 1 / 0")
            )  # Real PostgreSQL transaction failure.

    client = TestClient(app)
    monkeypatch.setattr(service, "persist_message", fail_second)
    assert signed(client, data).status_code == 503
    assert graph_counts(webhook_database) == [0, 0, 0, 0]
    monkeypatch.setattr(service, "persist_message", original)
    assert signed(client, data).status_code == 200
    assert signed(client, data).status_code == 200
    assert graph_counts(webhook_database) == [1, 1, 1, 2]


def test_postgres_http_commit_failure_rolls_back_and_retries(webhook_database):
    def fail_commit(connection):
        raise OperationalError("synthetic commit failure", {}, Exception("synthetic"))

    client = TestClient(app)
    event.listen(webhook_database, "commit", fail_commit)
    try:
        assert signed(client, payload()).status_code == 503
        assert graph_counts(webhook_database) == [0, 0, 0, 0]
    finally:
        event.remove(webhook_database, "commit", fail_commit)
    assert signed(client, payload()).status_code == 200
    assert graph_counts(webhook_database) == [1, 1, 1, 1]


def test_postgres_http_lock_timeout_then_retry(webhook_database):
    client = TestClient(app)
    with Session(webhook_database) as first, first.begin():
        lock_accounts(first, {"2000"})
        assert signed(client, payload()).status_code == 503
        assert graph_counts(webhook_database) == [0, 0, 0, 0]
    assert signed(client, payload()).status_code == 200
    assert graph_counts(webhook_database) == [1, 1, 1, 1]
