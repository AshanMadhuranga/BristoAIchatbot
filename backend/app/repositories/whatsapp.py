"""Reuse Phase 2 identities and provider-scoped message uniqueness."""

import hashlib

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.integrations.whatsapp import ReceivedMessage
from app.models.domain import Conversation, Customer, CustomerChannelIdentity, Message


def lock_accounts(session: Session, accounts: set[str]) -> None:
    # All receiver workers use the same transaction lock, including first contact.
    # Sorted acquisition prevents deadlocks for batches. Hash collisions only serialize.
    session.execute(text("SET LOCAL lock_timeout = '2s'"))
    session.execute(text("SET LOCAL statement_timeout = '3s'"))
    for account in sorted(accounts):
        key = int.from_bytes(
            hashlib.sha256(("bristo:whatsapp:" + account).encode()).digest()[:8],
            "big",
            signed=True,
        )
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def persist_message(session: Session, incoming: ReceivedMessage) -> Message | None:
    scope = "whatsapp:" + incoming.account_id
    if (
        session.scalar(
            select(Message.id).where(
                Message.provider_scope == scope,
                Message.external_id == incoming.external_id,
            )
        )
        is not None
    ):
        return
    identity = session.scalar(
        select(CustomerChannelIdentity).where(
            CustomerChannelIdentity.channel == "whatsapp",
            CustomerChannelIdentity.account_id == incoming.account_id,
            CustomerChannelIdentity.external_id == incoming.sender,
        )
    )
    if identity is None:
        customer = Customer(display_name="WhatsApp customer")
        session.add(customer)
        session.flush()
        identity = CustomerChannelIdentity(
            customer_id=customer.id,
            channel="whatsapp",
            account_id=incoming.account_id,
            external_id=incoming.sender,
            verified=False,
        )
        session.add(identity)
        session.flush()
    conversation = session.scalar(
        select(Conversation)
        .where(Conversation.identity_id == identity.id, Conversation.status == "open")
        .order_by(Conversation.created_at, Conversation.id)
        .limit(1)
        .with_for_update()
    )
    if conversation is None:
        conversation = Conversation(identity_id=identity.id, status="open")
        session.add(conversation)
        session.flush()
    conversation.inbound_count += 1
    message = Message(
        acceptance_sequence=conversation.inbound_count,
        conversation_id=conversation.id,
        provider_scope=scope,
        external_id=incoming.external_id,
        direction="inbound",
        body=incoming.body,
        provider_timestamp=incoming.provider_timestamp,
    )
    session.add(message)
    session.flush()
    return message
