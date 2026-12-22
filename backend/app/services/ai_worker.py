"""One bounded, explicitly invoked mock-only queue drain."""

import argparse
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_engine
from app.integrations.ai import MockAIProvider
from app.models.domain import AIProcessing, IntegrationJob
from app.services.ai_orchestration import (
    InvalidInboundSource,
    process_message,
    quarantine_expired,
)
from app.services.ai_queue import INTEGRATION
from app.services.knowledge_retrieval import EmptyRetriever

LEASE = timedelta(minutes=16)
MAX_CLAIMS = 2


class LostClaim(Exception):
    pass


def _claim(engine):
    with Session(engine) as session, session.begin():
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        now = session.scalar(select(func.now()))
        job = session.scalar(
            select(IntegrationJob)
            .where(
                IntegrationJob.integration == INTEGRATION,
                or_(
                    IntegrationJob.status == "pending",
                    and_(
                        IntegrationJob.status == "running",
                        IntegrationJob.updated_at < now - LEASE,
                    ),
                ),
            )
            .order_by(IntegrationJob.created_at, IntegrationJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        prefix, _, value = job.idempotency_key.partition(":")
        try:
            source = UUID(value)
            if prefix != INTEGRATION:
                raise ValueError
        except ValueError:
            job.status = "failed"
            job.failure_reason = "invalid_identifier"
            return (job.id, None, job.attempts)
        if job.attempts:
            # A committed processing claim precedes all provider I/O. Reconcile
            # from durable facts only; never call the provider for recovery.
            processing = session.scalar(
                select(AIProcessing)
                .where(AIProcessing.source_message_id == source)
                .with_for_update()
            )
            if processing is not None:
                quarantine_expired(processing, now)
                if processing.status == "running":
                    job.updated_at = now
                else:
                    job.status = (
                        "succeeded" if processing.status == "completed" else "failed"
                    )
                return job.id, None, job.attempts
            if job.attempts >= MAX_CLAIMS:
                job.status = "failed"
                job.failure_reason = "claims_exhausted"
                return job.id, None, job.attempts
        job.status = "running"
        job.attempts += 1
        job.updated_at = now
        return job.id, source, job.attempts


def _run_one(engine, provider):
    claim = _claim(engine)
    if claim is None:
        return False
    job_id, source, attempt = claim
    if source is None:
        return True

    def check_owner(session, message):
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        job = session.get(IntegrationJob, job_id, with_for_update=True)
        if job.status != "running" or job.attempts != attempt:
            raise LostClaim

    try:
        result = process_message(
            engine, source, provider, EmptyRetriever(), before_claim=check_owner
        )
    except LostClaim:
        return True
    except InvalidInboundSource:
        # Source removed or no longer inbound prior to processing.
        result = {"status": "failed", "queue_failure": "missing_source"}
    with Session(engine) as session, session.begin():
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        job = session.get(IntegrationJob, job_id, with_for_update=True)
        # An overlapping manual claim can still be running; reconcile after lease expiry.
        if (
            job.status == "running"
            and job.attempts == attempt
            and result["status"] != "running"
        ):
            job.status = "succeeded" if result["status"] == "completed" else "failed"
            job.failure_reason = result.get("queue_failure")
    return True


def drain(engine, limit=10):
    settings = get_settings()
    if not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100")
    if not settings.ai_scheduling_enabled:
        return 0
    if (
        settings.ai_provider != "mock"
        or settings.ai_openai_enabled
        or settings.whatsapp_outbound_enabled
        or settings.ai_openai_synthetic_trial
        or settings.ai_conversation_enabled
    ):
        raise ValueError("Scheduled processing requires isolated mock-only settings")
    processed = 0
    while processed < limit and _run_one(engine, MockAIProvider()):
        processed += 1
    return processed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    try:
        print("Queue entries handled:", drain(get_engine(), args.limit))
    except Exception:  # noqa: BLE001 -- suppress SQL parameters in CLI output
        raise SystemExit(
            "Worker stopped; inspect durable queue and processing status."
        ) from None


if __name__ == "__main__":
    main()
