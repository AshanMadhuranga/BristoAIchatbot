"""Opt-in local trial: exact fictional fixture, one analysis, no retrieval.

The fixture text is the reviewed allowlist, not a claim inferred from test flags.
No fixture rows are created or existing records repaired by this module.
"""

import json

from sqlalchemy import func, select

from app.integrations.ai import AIProviderError
from app.integrations.openai_ai import OpenAIProvider
from app.models.domain import (
    AIProcessing,
    Conversation,
    Customer,
    CustomerChannelIdentity,
    Message,
)
from app.services.ai_orchestration import process_message
from app.services.knowledge_retrieval import EmptyRetriever

FIXTURE_ACCOUNT = "openai-fictional-trial-v1"
FIXTURE_NAME = "FICTIONAL OPENAI TRIAL"
FIXTURE_TEXT = (
    "This is a fictional test conversation. Please tell me about the imaginary "
    "Moonberry sample. No real customer, product or order is involved."
)


def validate_settings(settings):
    if (
        not settings.ai_openai_synthetic_trial
        or settings.app_env != "development"
        or settings.ai_provider != "openai"
        or not settings.ai_openai_enabled
        or settings.whatsapp_outbound_enabled
        or settings.ai_max_attempts != 1
        or not settings.openai_model
    ):
        raise AIProviderError("configuration")


def validate_fixture(session, source, *, expected_claim_id=None):
    """Check provenance and no claim, or exactly the invocation's finalizing claim.

    This validation never enables AI or creates a processing record.
    """
    if source is None or source.direction != "inbound":
        raise AIProviderError("trial_data_rejected")
    # Parent locks prevent concurrent child inserts during the claim snapshot.
    conversation = session.get(
        Conversation, source.conversation_id, with_for_update=True
    )
    identity = session.get(
        CustomerChannelIdentity, conversation.identity_id, with_for_update=True
    )
    customer = session.get(Customer, identity.customer_id, with_for_update=True)
    if (
        not all(row.is_test_data for row in (source, conversation, identity, customer))
        or source.body != FIXTURE_TEXT
        or source.provider_scope is not None
        or source.external_id is not None
        or conversation.status != "open"
        or identity.channel != "website"
        or identity.account_id != FIXTURE_ACCOUNT
        or identity.external_id != FIXTURE_ACCOUNT
        or customer.display_name != FIXTURE_NAME
        or customer.preferred_language != "en"
        or session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == conversation.id)
        )
        != 1
        or session.scalar(
            select(func.count())
            .select_from(Conversation)
            .where(Conversation.identity_id == identity.id)
        )
        != 1
        or session.scalar(
            select(func.count())
            .select_from(CustomerChannelIdentity)
            .where(CustomerChannelIdentity.customer_id == customer.id)
        )
        != 1
        or session.scalar(
            select(AIProcessing.id).where(AIProcessing.source_message_id == source.id)
        )
        != expected_claim_id
    ):
        raise AIProviderError("trial_data_rejected")


def run_trial(engine, message_id, settings, *, transport=None):
    validate_settings(settings)
    provider = OpenAIProvider(settings, transport=transport)

    def before_claim(session, source):
        validate_fixture(session, source)
        # Only this exact snapshot can cross the HTTP boundary. Any later context
        # mutation fails closed; no history, knowledge, names or identifiers leave.
        provider.http._trial_input = [
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "messages": [{"role": "user", "text": FIXTURE_TEXT}],
                        "preferred_language": "en",
                    },
                    ensure_ascii=False,
                ),
            }
        ]

    def before_finalize(session, source, claim_id):
        # Recheck all provenance while accepting only this invocation's claim.
        # This never rearms the adapter's one-use HTTP authorization.
        validate_fixture(session, source, expected_claim_id=claim_id)

    return process_message(
        engine,
        message_id,
        provider,
        EmptyRetriever(),
        before_claim=before_claim,
        before_finalize=before_finalize,
    )
