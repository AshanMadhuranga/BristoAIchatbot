# ruff: noqa: F811
# Imported pytest fixtures are injected by argument name.
"""Fictional batch evidence; independent PostgreSQL sessions and controlled locks."""

import copy
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from expiry_observation import observe_expiry, wait_for_database_lock
from sqlalchemy import event, text
from sqlalchemy.orm import Session
from test_ai_postgres import inbound, provider, unit_vector
from test_knowledge_security import wait_past
from test_product_retrieval import (  # noqa: F401
    catalogue,
    databases,
    engine,
    lock_variant,
    retriever,
    webhook_database,
)

from app.integrations.ai import Citation, Draft, MockEmbeddingProvider
from app.models.domain import AIProcessing, KnowledgeDocument, ProductVariant
from app.services.ai_orchestration import (
    eligible_for_review,
    process_message,
    revalidate_sources,
)
from app.services.demo_catalogue import identifier
from app.services.knowledge_lifecycle import (
    create_revision,
    evidence_lock,
    transition_revision,
)
from app.services.knowledge_retrieval import RetrievalResult, index_document

QUERY = "TEST-NF-24 warranty"


def evidence_pair(
    catalogue, *, expiring=False, global_first=False, multiple_chunks=False
):
    runtime, admin, _, actor = catalogue
    document_ids = sorted([uuid4(), uuid4()], key=str)
    revisions = []
    with admin.connect() as connection:
        deadline = connection.scalar(text("SELECT clock_timestamp()")) + timedelta(
            seconds=20
        )
    for index, document_id in enumerate(document_ids):
        bodies = [
            f"FICTIONAL TEST-NF-24 warranty source {index}, part {part}"
            for part in range(2 if index == 0 and multiple_chunks else 1)
        ]
        with Session(admin) as session, session.begin():
            session.add(
                KnowledgeDocument(
                    id=document_id, title="FICTIONAL batch evidence", is_test_data=True
                )
            )
            session.flush()
            variant = session.get(ProductVariant, identifier("TEST-NF-24"))
            revision = create_revision(
                session,
                document_id,
                actor,
                contents=bodies,
                kind="warranty",
                market="LK",
                language="en",
                product_id=variant.product_id,
                variant_id=None if index == 0 and global_first else variant.id,
                valid_from=deadline - timedelta(days=1),
                valid_until=deadline if index == 0 and expiring else None,
                provenance="FICTIONAL controlled batch regression",
                reason="FICTIONAL",
            )
            transition_revision(session, revision.id, actor, "in_review", "FICTIONAL")
            transition_revision(session, revision.id, actor, "approved", "FICTIONAL")
            revisions.append(revision.id)
        vector = unit_vector()
        if index == 1:
            vector[0], vector[1] = 0.9, (1 - 0.9**2) ** 0.5
        index_document(
            admin, document_id, MockEmbeddingProvider({body: vector for body in bodies})
        )
        with Session(admin) as session, session.begin():
            transition_revision(session, revisions[-1], actor, "published", "FICTIONAL")
    sources = retriever(catalogue, [QUERY]).search(QUERY).sources
    assert {s.revision_id for s in sources} == {str(r) for r in revisions}
    assert sources[0].revision_id == str(revisions[0])
    ai = provider()
    ai.draft = Draft(
        outcome="answer",
        language="en",
        answer_text="\n\n".join(s.content for s in sources),
        citations=[
            Citation(document_id=s.document_id, chunk_id=s.chunk_id, quote=s.content)
            for s in sources
        ],
    )

    class FixedRetriever:
        def search(self, query):
            return RetrievalResult(sources)

    result = process_message(runtime, inbound(runtime, QUERY), ai, FixedRetriever())
    assert result["eligible_for_review"]
    return {
        "documents": document_ids,
        "revisions": revisions,
        "deadline": deadline,
        "result": result,
    }


def document_key(identifier):
    return int.from_bytes(
        hashlib.sha256(("bristo:knowledge:" + str(identifier)).encode()).digest()[:8],
        "big",
        signed=True,
    )


def eligibility(runtime, record):
    with Session(runtime) as session, session.begin():
        return eligible_for_review(
            session, session.get(AIProcessing, UUID(record["id"]))
        )


@pytest.mark.parametrize("operation", ["eligibility", "retrieval"])
@pytest.mark.parametrize("wait_on", ["document", "catalogue"])
def test_multi_source_expiry_after_all_locks(catalogue, operation, wait_on, monkeypatch):
    with observe_expiry(*catalogue[:2], monkeypatch) as measurements:
        check_multi_source_expiry(catalogue, operation, wait_on, measurements)


def check_multi_source_expiry(catalogue, operation, wait_on, measurements):
    data = evidence_pair(catalogue, expiring=True, global_first=wait_on == "catalogue")
    measurements.update(deadline=data["deadline"], operation=operation, wait_on=wait_on)
    runtime, admin = catalogue[:2]
    reached, samples = threading.Event(), []
    waiting = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT clock_timestamp()"):
            samples.append(statement)
        if "pg_advisory_xact_lock_shared" in statement and (
            (
                wait_on == "document"
                and parameters.get("key") == document_key(data["documents"][1])
            )
            or (wait_on == "catalogue" and "bristo:variant:" in statement)
        ):
            waiting.append(conn.connection.driver_connection.info.backend_pid)
            reached.set()

    def decision():
        return (
            eligibility(runtime, data["result"])
            if operation == "eligibility"
            else retriever(catalogue, [QUERY]).search(QUERY)
        )

    event.listen(runtime, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with Session(admin) as blocker, blocker.begin():
                if wait_on == "document":
                    evidence_lock(blocker, data["documents"][1])
                else:
                    lock_variant(blocker)
                before_wait = blocker.scalar(text("SELECT clock_timestamp()"))
                measurements["before_wait"] = before_wait
                assert before_wait < data["deadline"]
                blocker_pid = blocker.scalar(text("SELECT pg_backend_pid()"))
                future = pool.submit(decision)
                assert reached.wait(10)
                wait_for_database_lock(admin, waiting[0], blocker_pid)
                measurements.update(
                    waiting_pid=waiting[0], blocker_pid=blocker_pid,
                    database_lock_wait_confirmed=True,
                )
                assert not samples, "Clock sampled before complete lock acquisition"
                wait_past(blocker, data["deadline"])
            result = future.result(timeout=15)
        if operation == "eligibility":
            assert result is False
        else:
            assert {s.revision_id for s in result.sources} == {
                str(data["revisions"][1])
            }
        assert len(samples) == 1
    finally:
        event.remove(runtime, "before_cursor_execute", observe)


def test_duplicate_document_and_variant_locks_are_deduplicated(catalogue):
    data = evidence_pair(catalogue, multiple_chunks=True)
    calls, after_sample = [], []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if calls and calls[-1][0] == "clock":
            after_sample.append(statement)
        if "pg_advisory_xact_lock_shared" in statement:
            calls.append(
                ("variant", parameters["identifier"])
                if "bristo:variant:" in statement
                else ("document", parameters["key"])
            )
        if statement.startswith("SELECT clock_timestamp()"):
            calls.append(("clock", None))

    event.listen(catalogue[0], "before_cursor_execute", observe)
    try:
        with Session(catalogue[0]) as session, session.begin():
            assert revalidate_sources(session, data["result"]["result"])
        assert calls == [("document", document_key(d)) for d in data["documents"]] + [
            ("variant", str(identifier("TEST-NF-24"))),
            ("clock", None),
        ]
        assert not after_sample
    finally:
        event.remove(catalogue[0], "before_cursor_execute", observe)


def test_reversed_citations_use_same_lock_order_in_independent_sessions(catalogue):
    data = evidence_pair(catalogue)
    second = copy.deepcopy(data["result"]["result"])
    second["citations"].reverse()
    # The accepted legacy response must still match its excerpt ordering.
    prefix = data["result"]["result"]["response"].split("\n\n", 1)[0]
    second["response"] = (
        prefix + "\n\n" + "\n\n".join(c["quote"] for c in second["citations"])
    )
    orders, waiting, reached = {}, set(), threading.Event()

    def observe(conn, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock_shared" in statement and "key" in parameters:
            pid = conn.connection.driver_connection.info.backend_pid
            orders.setdefault(pid, []).append(parameters["key"])
            if parameters["key"] == document_key(data["documents"][1]):
                waiting.add(pid)
                if len(waiting) == 2:
                    reached.set()

    def check(result):
        with Session(catalogue[0]) as session, session.begin():
            return revalidate_sources(session, result)

    event.listen(catalogue[0], "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            with Session(catalogue[1]) as blocker, blocker.begin():
                evidence_lock(blocker, data["documents"][1])
                futures = [
                    pool.submit(check, result)
                    for result in (data["result"]["result"], second)
                ]
                assert reached.wait(10), (
                    "Both independent sessions must reach the actual held lock"
                )
            assert all(f.result(timeout=15) for f in futures)
        assert len(orders) == 2
        assert all(
            order == [document_key(d) for d in data["documents"]]
            for order in orders.values()
        )
    finally:
        event.remove(catalogue[0], "before_cursor_execute", observe)


def replacement(catalogue, document):
    body = "FICTIONAL replacement warranty"
    with Session(catalogue[1]) as session, session.begin():
        revision = create_revision(
            session,
            document,
            catalogue[3],
            contents=[body],
            kind="warranty",
            market="LK",
            language="en",
            variant_id=identifier("TEST-NF-24"),
            valid_from=session.scalar(text("SELECT clock_timestamp()"))
            - timedelta(days=1),
            provenance="FICTIONAL replacement",
            reason="FICTIONAL",
        )
        transition_revision(
            session, revision.id, catalogue[3], "in_review", "FICTIONAL"
        )
        transition_revision(session, revision.id, catalogue[3], "approved", "FICTIONAL")
        key = revision.id
    index_document(catalogue[1], document, MockEmbeddingProvider({body: unit_vector()}))
    return key


@pytest.mark.parametrize("change", ["withdrawal", "replacement", "catalogue"])
def test_multi_source_change_while_waiting_refreshes_every_source(catalogue, change):
    data = evidence_pair(catalogue)
    new_revision = (
        replacement(catalogue, data["documents"][1])
        if change == "replacement"
        else None
    )
    reached = threading.Event()

    def observe(conn, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock_shared" in statement and (
            (change == "catalogue" and "bristo:variant:" in statement)
            or (
                change != "catalogue"
                and parameters.get("key") == document_key(data["documents"][1])
            )
        ):
            reached.set()

    event.listen(catalogue[0], "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with Session(catalogue[1]) as blocker, blocker.begin():
                if change == "catalogue":
                    lock_variant(blocker)
                else:
                    evidence_lock(blocker, data["documents"][1])
                future = pool.submit(eligibility, catalogue[0], data["result"])
                assert reached.wait(10)
                if change == "catalogue":
                    blocker.get(
                        ProductVariant, identifier("TEST-NF-24")
                    ).conflicted = True
                    blocker.flush()
                elif change == "withdrawal":
                    transition_revision(
                        blocker,
                        data["revisions"][1],
                        catalogue[3],
                        "retired",
                        "FICTIONAL controlled withdrawal",
                    )
                else:
                    transition_revision(
                        blocker,
                        new_revision,
                        catalogue[3],
                        "published",
                        "FICTIONAL replacement",
                        expected_publication=data["revisions"][1],
                    )
            assert future.result(timeout=15) is False
    finally:
        event.remove(catalogue[0], "before_cursor_execute", observe)


@pytest.mark.parametrize(
    "field,value",
    [
        ("manifest_hash", "forged"),
        ("content_hash", "forged"),
        ("quote", "unapproved quote"),
        ("document_id", str(uuid4())),
        ("revision_id", str(uuid4())),
    ],
)
def test_batch_citation_identity_hash_and_quote_fail_closed(catalogue, field, value):
    data = evidence_pair(catalogue)
    result = copy.deepcopy(data["result"]["result"])
    result["citations"][0][field] = value
    with Session(catalogue[0]) as session, session.begin():
        assert not revalidate_sources(session, result)
