"""Explicit local-only fictional fixtures. No prices or business policies."""

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_engine
from app.models.domain import (
    Conversation,
    Customer,
    CustomerChannelIdentity,
    KnowledgeDocument,
    Message,
    Product,
    ProductCategory,
    SupportTicket,
)


def seed(session: Session) -> None:
    settings = get_settings()
    url = session.bind.url
    if (
        settings.app_env != "development"
        or url.host not in {"localhost", "127.0.0.1"}
        or url.database not in {"bristo_local", "bristo_phase2_test"}
    ):
        raise RuntimeError("Seeds require an approved local development database")
    session.execute(text("SELECT pg_advisory_xact_lock(924201)"))

    def add(model, key, **values):
        identifier = uuid.uuid5(uuid.NAMESPACE_URL, "bristo-fictional:" + key)
        if session.get(model, identifier) is None:
            session.add(model(id=identifier, is_test_data=True, **values))
            session.flush()
        return identifier

    category = add(ProductCategory, "category", name="FICTIONAL TEST cookware")
    add(
        Product,
        "product",
        sku="TEST-PAN-001",
        name="FICTIONAL TEST pan - not an official product",
        category_id=category,
        price=None,
    )
    for channel in ("whatsapp", "facebook", "website"):
        customer = add(
            Customer,
            channel + "customer",
            display_name="FICTIONAL TEST customer " + channel,
        )
        identity = add(
            CustomerChannelIdentity,
            channel + "identity",
            customer_id=customer,
            channel=channel,
            account_id="fictional-test-account",
            external_id="fictional-test-" + channel,
        )
        conversation = add(Conversation, channel + "conversation", identity_id=identity)
        add(
            Message,
            channel + "message",
            conversation_id=conversation,
            provider_scope="fictional-test:" + channel,
            external_id="test-message-001",
            direction="inbound",
            body="FICTIONAL TEST: example cookware inquiry, no real customer.",
        )
        add(
            SupportTicket,
            channel + "ticket",
            conversation_id=conversation,
            subject="FICTIONAL TEST support request",
        )
    add(
        KnowledgeDocument,
        "document",
        title="FICTIONAL TEST metadata - no approved business knowledge",
    )
    session.commit()


if __name__ == "__main__":
    with Session(get_engine()) as session:
        seed(session)
    print("Fictional development seed complete; safe to rerun")
