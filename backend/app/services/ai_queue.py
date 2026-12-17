"""Durable inbound scheduling; importing this module never constructs a provider."""

from app.models.domain import IntegrationJob

INTEGRATION = "whatsapp_ai_draft"


def schedule(session, message):
    session.add(
        IntegrationJob(
            integration=INTEGRATION,
            idempotency_key=f"{INTEGRATION}:{message.id}",
            status="pending",
            is_test_data=message.is_test_data,
        )
    )
