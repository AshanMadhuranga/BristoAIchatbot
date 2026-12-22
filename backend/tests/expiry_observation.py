"""Test-only timing observations; output only when an expiry test fails."""

import json
import threading
import time
from contextlib import contextmanager

from sqlalchemy import event, text


def wait_for_database_lock(observer, waiter, blocker, timeout=10):
    """Confirm an ungranted advisory lock blocked by this test's owner."""
    deadline = time.monotonic() + timeout
    with observer.connect() as connection:
        while True:
            if connection.scalar(
                text(
                    "SELECT :blocker = ANY(pg_blocking_pids(:waiter)) AND EXISTS "
                    "(SELECT 1 FROM pg_locks WHERE pid=:waiter "
                    "AND locktype='advisory' AND NOT granted)"
                ),
                {"blocker": blocker, "waiter": waiter},
            ):
                return
            remaining = deadline - time.monotonic()
            assert remaining > 0, "Worker did not enter the expected database lock wait"
            threading.Event().wait(min(0.01, remaining))


@contextmanager
def observe_expiry(runtime, admin, monkeypatch):
    from app.services import knowledge_lifecycle

    measurements = {"events": []}

    def record(kind, **values):
        measurements["events"].append(
            {
                "kind": kind,
                "monotonic_ns": time.perf_counter_ns(),
                "thread": threading.get_ident(),
                **values,
            }
        )

    original = knowledge_lifecycle._ready_at

    def ready(revision, chunks, now):
        result = original(revision, chunks, now)
        record(
            "expiry_decision",
            revision=str(revision.id),
            valid_until=revision.valid_until,
            checked_at=now,
            ready=result,
        )
        return result

    def before(conn, cursor, statement, parameters, context, executemany):
        kind = (
            "shared_lock"
            if "pg_advisory_xact_lock_shared" in statement
            else "clock"
            if statement.startswith("SELECT clock_timestamp()")
            else None
        )
        if kind:
            context._expiry_observation = (kind, time.perf_counter_ns())

    def after(conn, cursor, statement, parameters, context, executemany):
        sample = getattr(context, "_expiry_observation", None)
        if sample:
            record(
                sample[0],
                elapsed_ns=time.perf_counter_ns() - sample[1],
                pid=conn.connection.driver_connection.info.backend_pid,
            )

    with monkeypatch.context() as patch:
        patch.setattr(knowledge_lifecycle, "_ready_at", ready)
        for engine in (runtime, admin):
            event.listen(engine, "before_cursor_execute", before)
            event.listen(engine, "after_cursor_execute", after)
        try:
            yield measurements
        except Exception:
            # Never SQL text, parameters, credentials, customer text or provider data.
            print(
                "Expiry failure measurements: " + json.dumps(measurements, default=str)
            )
            raise
        finally:
            for engine in (runtime, admin):
                event.remove(engine, "before_cursor_execute", before)
                event.remove(engine, "after_cursor_execute", after)
