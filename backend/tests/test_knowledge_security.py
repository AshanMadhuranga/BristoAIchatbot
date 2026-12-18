"""Security and clock/lock regressions on fictional disposable PostgreSQL schemas."""

# ruff: noqa: F811 -- imported pytest fixtures intentionally appear as arguments

import importlib.util
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from test_ai_postgres import (  # noqa: F401
    databases,
    engine,
    grounded_provider,
    inbound,
    unit_vector,
    webhook_database,
)
from test_knowledge_lifecycle import (  # noqa: F401
    action,
    approve,
    corpus,
    draft,
    embed,
    publish,
    retrieve,
)

from app.integrations.ai import MockEmbeddingProvider
from app.models.domain import (
    AIProcessing,
    KnowledgeChunk,
    KnowledgeDocument,
    StorageObject,
)
from app.services.ai_orchestration import eligible_for_review, process_message
from app.services.knowledge_lifecycle import published_now
from app.services.knowledge_retrieval import PgvectorRetriever, index_document


def storage(corpus, purpose, deleted=False):
    with Session(corpus[1]) as session, session.begin():
        obj = StorageObject(
            object_key=str(uuid4()),
            original_name="fictional.txt",
            mime_type="text/plain",
            size_bytes=10,
            sha256="a" * 64,
            purpose=purpose,
            owner_subject="fictional",
            is_test_data=True,
            deleted_at=datetime.now(UTC) if deleted else None,
        )
        session.add(obj)
        session.flush()
        return obj.id


@pytest.mark.parametrize(
    "purpose,referenced,deleted",
    [
        ("knowledge", False, False),
        ("knowledge", False, True),
        ("complaint", True, False),
    ],
)
def test_runtime_cannot_indirectly_withdraw_or_resurrect(
    corpus, purpose, referenced, deleted
):
    identifier = storage(corpus, purpose, deleted)
    if referenced:
        with Session(corpus[1]) as session, session.begin():
            session.get(KnowledgeDocument, corpus[3]).storage_id = identifier
    for clause in (
        "deleted_at=clock_timestamp()",
        "deleted_at=NULL",
        "sha256='forged'",
        "purpose='complaint'",
    ):
        with pytest.raises(DBAPIError), corpus[0].begin() as connection:
            connection.execute(
                text(f"UPDATE storage_objects SET {clause} WHERE id=:id"),
                {"id": identifier},
            )
    # Grant DELETE temporarily to prove the trigger also protects that alternative path.
    with corpus[1].begin() as connection:
        connection.exec_driver_sql("GRANT DELETE ON storage_objects TO bristo_runtime")
    with pytest.raises(DBAPIError), corpus[0].begin() as connection:
        connection.execute(
            text("DELETE FROM storage_objects WHERE id=:id"), {"id": identifier}
        )


def test_nonknowledge_uploads_and_legacy_delete(corpus):
    identifier = storage(corpus, "complaint")
    with corpus[0].begin() as connection:
        assert (
            connection.execute(
                text(
                    "UPDATE storage_objects SET deleted_at=clock_timestamp() WHERE id=:id"
                ),
                {"id": identifier},
            ).rowcount
            == 1
        )
    with Session(corpus[1]) as session, session.begin():
        legacy = KnowledgeChunk(
            document_id=corpus[3], position=0, content="FICTIONAL legacy"
        )
        session.add(legacy)
        session.flush()
        key = legacy.id
    with corpus[1].begin() as connection:
        assert (
            connection.execute(
                text("DELETE FROM knowledge_chunks WHERE id=:id"), {"id": key}
            ).rowcount
            == 1
        )


def test_truncate_and_leftover_column_privileges(corpus):
    from app.services.provision_runtime import grant_runtime

    with corpus[1].begin() as connection:
        connection.exec_driver_sql(
            "GRANT UPDATE (manifest_hash), TRUNCATE ON knowledge_revisions TO bristo_runtime"
        )
        connection.exec_driver_sql("GRANT TRUNCATE ON storage_objects TO bristo_runtime")
        schema = connection.scalar(text("SELECT current_schema()"))
        grant_runtime(connection.connection.driver_connection, schema)
    for sql in (
        "UPDATE knowledge_revisions SET manifest_hash='forged'",
        "TRUNCATE knowledge_review_events",
        "TRUNCATE storage_objects CASCADE",
    ):
        with pytest.raises(DBAPIError), corpus[0].begin() as connection:
            connection.execute(text(sql))


def wait_past(connection, deadline):
    # Synchronize using database wall-clock and a known deadline, not an assumed sleep duration.
    connection.execute(
        text(
            "SELECT pg_sleep(GREATEST(0, EXTRACT(EPOCH FROM (:deadline - clock_timestamp()))) + 0.02)"
        ),
        {"deadline": deadline},
    )
    assert connection.scalar(select(text("clock_timestamp()"))) > deadline


def test_long_transaction_cannot_publish_expired_evidence(corpus):
    deadline = datetime.now(UTC) + timedelta(seconds=30)
    revision = draft(corpus, valid_until=deadline)
    approve(corpus, revision)
    embed(corpus)
    with Session(corpus[1]) as session, session.begin():
        started = session.scalar(select(text("now()")))
        assert started < deadline
        wait_past(session, deadline)
        assert session.scalar(select(text("now()"))) < deadline
        with pytest.raises(ValueError):
            from app.services.knowledge_lifecycle import transition_revision

            transition_revision(
                session, revision, corpus[2], "published", "fictional expiry"
            )


def test_long_transaction_cannot_review_or_retrieve_expired_evidence(corpus):
    deadline = datetime.now(UTC) + timedelta(seconds=30)
    revision = draft(corpus, valid_until=deadline)
    publish(corpus, revision)
    with Session(corpus[0]) as session, session.begin():
        source = retrieve(corpus)[0]
        message = inbound(corpus[0])
        process_message(
            corpus[0],
            message,
            grounded_provider(source),
            PgvectorRetriever(
                corpus[0],
                MockEmbeddingProvider({"FICTIONAL customer question": unit_vector()}),
            ),
        )
        job = session.scalar(select(AIProcessing))
        assert eligible_for_review(session, job)
        wait_past(session, deadline)
        assert not eligible_for_review(session, job)
        assert not published_now(session, revision)
        assert not session.execute(
            PgvectorRetriever(corpus[0], MockEmbeddingProvider({})).query()
        ).all()


@pytest.mark.parametrize("path", ["migration", "provisioning"])
@pytest.mark.parametrize(
    "unsafe", ["owner", "createrole", "membership", "superuser", "bypassrls"]
)
def test_unsafe_runtime_installation_rejected(corpus, path, unsafe, monkeypatch):
    from app.services.knowledge_security import validate_runtime

    role = "knowledge_test_" + uuid4().hex
    parent = "knowledge_parent_" + uuid4().hex
    with corpus[1].begin() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
        connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        connection.exec_driver_sql(f'CREATE ROLE "{parent}" NOLOGIN')
    try:
        with (
            pytest.raises(RuntimeError, match="Unsafe runtime"),
            corpus[1].begin() as connection,
        ):
            if unsafe == "owner":
                connection.exec_driver_sql(
                    f'ALTER TABLE knowledge_documents OWNER TO "{role}"'
                )
            elif unsafe in {"superuser", "bypassrls"}:
                connection.exec_driver_sql(f'ALTER ROLE "{role}" {unsafe.upper()}')
            elif unsafe == "createrole":
                connection.exec_driver_sql(f'ALTER ROLE "{role}" CREATEROLE')
            else:
                connection.exec_driver_sql(f'GRANT "{parent}" TO "{role}"')
            if path == "migration":
                spec = importlib.util.spec_from_file_location(
                    "frozen_knowledge",
                    Path("migrations/versions/f420a9b713ce_knowledge_lifecycle.py"),
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                frozen = module.validate_runtime
                monkeypatch.setattr(
                    module,
                    "validate_runtime",
                    lambda conn, namespace: frozen(conn, namespace, role),
                )
                module.install_guards(connection.connection.driver_connection, schema)
            else:
                from app.services import knowledge_security
                from app.services.provision_runtime import grant_runtime

                monkeypatch.setattr(
                    knowledge_security,
                    "validate_runtime",
                    lambda conn, namespace: validate_runtime(conn, namespace, role),
                )
                grant_runtime(connection.connection.driver_connection, schema)

    finally:
        with corpus[1].begin() as connection:
            connection.exec_driver_sql(f'DROP ROLE "{role}"')
            connection.exec_driver_sql(f'DROP ROLE "{parent}"')


def test_withdrawal_after_candidates_is_not_returned(corpus):
    revision = draft(corpus)
    publish(corpus, revision)
    candidate_seen, release = Event(), Event()

    def pause(conn, cursor, statement, parameters, context, many):
        if "AS distance" in statement:
            candidate_seen.set()
            assert release.wait(15)

    event.listen(corpus[0], "after_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(retrieve, corpus)
            try:
                assert candidate_seen.wait(15)
                action(corpus, revision, "retired")
            finally:
                release.set()
            assert future.result() == []
    finally:
        event.remove(corpus[0], "after_cursor_execute", pause)


def test_retirement_during_indexing_prevents_embedding_commit(corpus):
    revision = draft(corpus)
    approve(corpus, revision)
    entered, release = Event(), Event()

    class PausedEmbedder:
        model = "fictional-vector"

        def embed(self, body):
            entered.set()
            assert release.wait(15)
            return MockEmbeddingProvider({body: unit_vector()}).embed(body)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(index_document, corpus[1], corpus[3], PausedEmbedder())
        try:
            assert entered.wait(15)
            action(corpus, revision, "retired")
        finally:
            release.set()
        with pytest.raises(ValueError):
            future.result()
    with Session(corpus[1]) as session:
        assert session.scalar(select(KnowledgeChunk)).embedding is None
