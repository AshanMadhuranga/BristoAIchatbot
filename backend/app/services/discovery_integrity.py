"""Use the database's frozen v1 contract before trusting stored discovery state."""

import json

from sqlalchemy import exists, select, text

from app.models.domain import AIProcessing, Message


def requires_discovery(session, conversation):
    """A committed conversation-format claim is a durable, monotonic floor."""
    return bool(
        conversation.discovery_version
        or conversation.discovery_state is not None
        or session.scalar(
            select(
                exists().where(
                    AIProcessing.source_message_id == Message.id,
                    Message.conversation_id == conversation.id,
                    AIProcessing.format_version == 2,
                )
            )
        )
    )


def valid_stored_state(session, conversation):
    state = conversation.discovery_state
    if state is None:
        return True
    if (
        not isinstance(state, dict)
        or state.get("state_version") != conversation.discovery_version
    ):
        return False
    return valid_proposed_state(
        session, conversation, state, conversation.discovery_version
    )


def valid_proposed_state(session, conversation, state, version):
    if not isinstance(state, dict) or state.get("state_version") != version:
        return False
    try:
        encoded = json.dumps(state, allow_nan=False)
    except (TypeError, ValueError):
        return False
    # Qualified to the connection's selected schema; fixture schemas cannot leak
    # into normal data. The function is invoker-only and grants no write rights.
    schema = session.scalar(text("SELECT current_schema()"))
    quoted = session.bind.dialect.identifier_preparer.quote(schema)
    return (
        session.scalar(
            text(
                f"SELECT {quoted}.discovery_state_valid(CAST(:state AS jsonb),:conversation,:schema)"
            ),
            {
                "state": encoded,
                "conversation": conversation.id,
                "schema": schema,
            },
        )
        is True
    )
