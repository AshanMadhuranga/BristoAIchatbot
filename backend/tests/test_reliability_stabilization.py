# ruff: noqa: F811
"""Permanent fictional ordering and guarded-runner regression coverage."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from expiry_observation import observe_expiry, wait_for_database_lock
from run_postgres import preflight_directory
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_ai_postgres import databases, engine, inbound, provider, webhook_database  # noqa: F401

from app.models.domain import Message
from app.services.ai_orchestration import process_message
from app.services.knowledge_retrieval import EmptyRetriever


@pytest.mark.parametrize(
    "case",
    [
        "equal_legacy_lower_uuid",
        "equal_legacy_higher_uuid",
        "equal_sequenced",
        "later",
        "delayed_provider",
    ],
)
def test_correction_effective_order(databases, case):
    runtime, _ = databases
    source = inbound(runtime)
    ai = provider()
    analyze = ai.analyze

    def correction(context, preferred):
        with Session(runtime) as session, session.begin():
            original = session.get(Message, source)
            original.acceptance_sequence = 1 if case == "equal_sequenced" else None
            session.add(
                Message(
                    id=UUID(
                        int=(2**128 - 1) if case == "equal_legacy_higher_uuid" else 1
                    ),
                    conversation_id=original.conversation_id,
                    direction="inbound",
                    body="FICTIONAL correction",
                    is_test_data=True,
                    created_at=original.created_at
                    + timedelta(
                        seconds=1 if case in {"later", "delayed_provider"} else 0
                    ),
                    acceptance_sequence=2
                    if case in {"equal_sequenced", "delayed_provider"}
                    else None,
                    provider_timestamp=original.created_at - timedelta(days=1)
                    if case == "delayed_provider"
                    else None,
                )
            )
        return analyze(context, preferred)

    ai.analyze = correction
    result = process_message(runtime, source, ai, EmptyRetriever())
    superseded = case in {"equal_legacy_higher_uuid", "equal_sequenced", "later"}
    assert result["error_code"] == ("superseded" if superseded else None)
    assert result["eligible_for_review"] is (not superseded)
    assert process_message(runtime, source, ai, EmptyRetriever()) == result
    assert len(ai.calls) == 1


def test_concurrent_correction_fences_old_completion(databases):
    runtime, _ = databases
    source = inbound(runtime)
    entered, release = threading.Event(), threading.Event()
    ai = provider()
    analyze = ai.analyze

    def paused(context, preferred):
        entered.set()
        assert release.wait(10)
        return analyze(context, preferred)

    ai.analyze = paused
    with ThreadPoolExecutor(max_workers=1) as pool:
        older = pool.submit(process_message, runtime, source, ai, EmptyRetriever())
        try:
            assert entered.wait(10)
            with Session(runtime) as session, session.begin():
                original = session.get(Message, source)
                correction = Message(
                    conversation_id=original.conversation_id,
                    direction="inbound",
                    body="FICTIONAL concurrent correction",
                    is_test_data=True,
                    created_at=original.created_at + timedelta(seconds=1),
                    acceptance_sequence=1,
                )
                session.add(correction)
                session.flush()
                correction_id = correction.id
            newer = process_message(
                runtime, correction_id, provider(), EmptyRetriever()
            )
            assert newer["eligible_for_review"]
        finally:
            release.set()
        old = older.result(timeout=10)
    assert old["error_code"] == "superseded" and not old["eligible_for_review"]
    assert process_message(runtime, source, ai, EmptyRetriever()) == old
    assert len(ai.calls) == 1


def test_preflight_unique_directory_preserves_existing_files(tmp_path):
    existing = tmp_path / "existing.txt"
    existing.write_text("FICTIONAL retained", encoding="utf-8")
    first, second = preflight_directory(tmp_path), preflight_directory(tmp_path)
    assert first != second
    assert first.parent.is_dir() and second.parent.is_dir()
    assert not first.exists() and not second.exists()
    assert existing.read_text(encoding="utf-8") == "FICTIONAL retained"
    assert list(first.parent.iterdir()) == []


@pytest.mark.parametrize(
    "operation", ["mkdir", "write_text", "read_text", "iterdir", "unlink", "rmdir"]
)
def test_preflight_reports_filesystem_failure(tmp_path, monkeypatch, operation):
    original = getattr(Path, operation)

    def fail(path, *args, **kwargs):
        if "preflight" in path.parts:
            raise PermissionError("FICTIONAL unavailable test directory")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, operation, fail)
        with pytest.raises(PermissionError):
            preflight_directory(tmp_path)


@pytest.mark.parametrize("fails", [False, True])
def test_expiry_observer_restores_and_only_reports_failure(monkeypatch, capsys, fails):
    from app.services import knowledge_lifecycle

    database = create_engine("sqlite://")
    admin = create_engine("sqlite://")
    original = knowledge_lifecycle._ready_at
    try:
        with monkeypatch.context() as patch:

            def sentinel(*args):
                return False

            patch.setattr(knowledge_lifecycle, "_ready_at", sentinel)
            expected = (
                pytest.raises(AssertionError, match="FICTIONAL test failure")
                if fails
                else nullcontext()
            )
            with expected, observe_expiry(database, admin, patch):
                revision = SimpleNamespace(
                    id=UUID(int=1), valid_until="FICTIONAL deadline"
                )
                assert (
                    knowledge_lifecycle._ready_at(revision, [], "FICTIONAL decision")
                    is False
                )
                if fails:
                    raise AssertionError("FICTIONAL test failure")
            assert knowledge_lifecycle._ready_at is sentinel
        assert knowledge_lifecycle._ready_at is original
        output = capsys.readouterr().out
        assert ("Expiry failure measurements:" in output) is fails
        if fails:
            assert "FICTIONAL decision" in output and "FICTIONAL deadline" in output
    finally:
        database.dispose()
        admin.dispose()


def test_lock_wait_observer_rejects_unconfirmed_wait():
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalar(self, *args):
            return False

    with pytest.raises(AssertionError, match="expected database lock wait"):
        wait_for_database_lock(SimpleNamespace(connect=Connection), 1, 2, timeout=0)


def test_runner_database_failure_stops_before_pytest(tmp_path, monkeypatch):
    import run_postgres

    disposed = []

    class Unavailable:
        def connect(self):
            raise OperationalError("FICTIONAL", {}, Exception("FICTIONAL"))

        def dispose(self):
            disposed.append(True)

    def factory(url, **kwargs):
        assert url.database == "postgres"
        assert kwargs["connect_args"] == {"connect_timeout": 5}
        return Unavailable()

    monkeypatch.setattr(
        run_postgres,
        "get_settings",
        lambda: SimpleNamespace(
            app_env="development",
            ai_provider="mock",
            ai_openai_enabled=False,
            ai_openai_synthetic_trial=False,
            whatsapp_outbound_enabled=False,
            ai_scheduling_enabled=False,
        ),
    )
    monkeypatch.setattr(
        run_postgres,
        "migration_url",
        lambda: "postgresql://fictional@127.0.0.1/bristo_local",
    )
    monkeypatch.setattr(
        run_postgres, "preflight_directory", lambda root: tmp_path / "pytest"
    )
    monkeypatch.setattr(run_postgres, "create_engine", factory)
    monkeypatch.setattr(
        run_postgres.subprocess, "call", lambda *a, **k: pytest.fail("pytest started")
    )
    with pytest.raises(SystemExit, match="Isolated PostgreSQL preflight failed"):
        run_postgres.main()
    assert disposed == [True]
