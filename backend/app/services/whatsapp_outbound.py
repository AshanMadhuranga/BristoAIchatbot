"""PostgreSQL outbox. No automatic retry after an ambiguous external side effect."""

import random
import re
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_engine
from app.integrations.whatsapp_cloud import WhatsAppCloud
from app.models.domain import Conversation, Message, WhatsAppOutbound, WhatsAppReceipt
from app.repositories.whatsapp import lock_accounts


def enqueue(
    session: Session, conversation_id: UUID, body: str, key: str
) -> WhatsAppOutbound:
    if (
        not 1 <= len(body) <= 4096
        or "\x00" in body
        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key)
    ):
        raise ValueError("Invalid outbound text or idempotency key")
    conversation = session.get(Conversation, conversation_id)
    if conversation is None or conversation.identity.channel != "whatsapp":
        raise ValueError("WhatsApp conversation required")
    identity = conversation.identity
    settings = get_settings()
    if (
        identity.account_id != settings.whatsapp_phone_number_id
        or identity.external_id not in settings.whatsapp_test_recipients
    ):
        raise ValueError("Receiving account or test recipient not allowed")
    lock_accounts(session, {identity.account_id})
    existing = session.scalar(
        select(WhatsAppOutbound).where(
            WhatsAppOutbound.account_id == identity.account_id,
            WhatsAppOutbound.idempotency_key == key,
        )
    )
    if existing:
        if (
            existing.message.conversation_id != conversation_id
            or existing.message.body != body
        ):
            raise ValueError("Idempotency key already used for different content")
        return existing
    message = Message(
        conversation_id=conversation_id,
        direction="outbound",
        body=body,
        provider_scope="whatsapp:" + identity.account_id,
    )
    session.add(message)
    session.flush()
    job = WhatsAppOutbound(
        message_id=message.id,
        account_id=identity.account_id,
        recipient=identity.external_id,
        idempotency_key=key,
    )
    session.add(job)
    session.flush()
    return job  # caller commits message + job atomically


def apply_receipt(session: Session, receipt: WhatsAppReceipt) -> None:
    query = (
        select(WhatsAppOutbound)
        .join(Message)
        .where(
            WhatsAppOutbound.account_id == receipt.account_id,
            WhatsAppOutbound.recipient == receipt.recipient,
            Message.external_id == receipt.external_id,
        )
    )
    job = session.scalar(query.with_for_update(of=WhatsAppOutbound))
    if job is None and receipt.callback_id:
        try:
            identifier = UUID(receipt.callback_id)
        except ValueError:
            return
        job = session.scalar(
            select(WhatsAppOutbound)
            .where(
                WhatsAppOutbound.id == identifier,
                WhatsAppOutbound.account_id == receipt.account_id,
                WhatsAppOutbound.recipient == receipt.recipient,
                WhatsAppOutbound.attempts > 0,
            )
            .with_for_update()
        )
    if job is None or (
        job.message.external_id and job.message.external_id != receipt.external_id
    ):
        return
    job.message.external_id = receipt.external_id
    advance(job, receipt.status)


def advance(job: WhatsAppOutbound, status: str):
    # Success evidence may resolve uncertain/failed states; late events never regress delivery.
    rank = {"sent": 1, "delivered": 2, "read": 3}
    if status in rank and rank[status] > rank.get(job.state, 0):
        if job.state != "failed" or status in {"delivered", "read"}:
            job.state, job.error_code = status, None
    elif status == "failed" and job.state not in {"delivered", "read"}:
        job.state, job.error_code = "failed", "delivery_failed"


def run_once(engine=None, client=None) -> bool:
    settings = get_settings()
    if not settings.whatsapp_outbound_enabled:
        return False
    engine = engine or get_engine()
    client = client or WhatsAppCloud(settings)
    with Session(engine) as session, session.begin():
        # Queue defaults and scheduling must use the same clock as PostgreSQL.
        now = session.scalar(select(func.now()))
        # A worker may have died after sending. Never reclaim a stale send for automatic resend.
        stale = session.scalars(
            select(WhatsAppOutbound)
            .where(
                WhatsAppOutbound.state == "sending",
                WhatsAppOutbound.claimed_at < now - timedelta(minutes=5),
            )
            .with_for_update(skip_locked=True)
        )
        for job in stale:
            job.state, job.error_code = "uncertain", "worker_interrupted"
        job = session.scalar(
            select(WhatsAppOutbound)
            .where(
                WhatsAppOutbound.state == "pending",
                WhatsAppOutbound.available_at <= now,
            )
            .order_by(WhatsAppOutbound.available_at, WhatsAppOutbound.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return False
        job.state, job.claimed_at = "sending", now
        job.attempts += 1
        identifier, account, recipient, body = (
            job.id,
            job.account_id,
            job.recipient,
            job.message.body,
        )
    # Claim is durable BEFORE any network I/O. DB failure here prevents sending.
    result = client.send_text(account, recipient, body, str(identifier))
    with Session(engine) as session, session.begin():
        lock_accounts(session, {account})
        job = session.scalar(
            select(WhatsAppOutbound)
            .where(WhatsAppOutbound.id == identifier)
            .with_for_update()
        )
        if result.provider_id:
            if (
                job.message.external_id
                and job.message.external_id != result.provider_id
            ):
                job.state, job.error_code = "uncertain", "provider_id_conflict"
                return True
            job.message.external_id = result.provider_id
            advance(job, "sent")
            session.flush()
            for receipt in session.scalars(
                select(WhatsAppReceipt).where(
                    WhatsAppReceipt.account_id == account,
                    WhatsAppReceipt.external_id == result.provider_id,
                )
            ):
                apply_receipt(session, receipt)
        elif job.state == "sending":
            job.error_code = result.error_code
            if result.outcome == "retry" and job.attempts < 5:
                job.state = "pending"
                seconds = max(
                    result.retry_after,
                    min(3600, 30 * 2 ** (job.attempts - 1)) + random.randint(0, 10),
                )
                job.available_at = session.scalar(select(func.now())) + timedelta(
                    seconds=seconds
                )
            else:
                job.state = "failed" if result.outcome == "retry" else result.outcome
    return True


if __name__ == "__main__":
    # One bounded dispatch per invocation; schedule externally, no Redis/Celery required.
    try:
        print(
            "Dispatch attempted"
            if run_once()
            else "No eligible dispatch (or sending disabled)"
        )
    except Exception:  # noqa: BLE001 -- sanitized CLI boundary
        raise SystemExit(
            "Dispatch failed; durable state retained for review. No automatic uncertain resend."
        ) from None
