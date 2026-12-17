"""Commit the whole accepted batch before returning; failed writes remain retryable."""

import hashlib
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_engine
from app.integrations.whatsapp import ReceivedMessage, ReceivedStatus
from app.models.domain import WhatsAppReceipt
from app.repositories.whatsapp import lock_accounts, persist_message
from app.services.ai_queue import schedule
from app.services.whatsapp_outbound import apply_receipt


def process_messages(messages: list[ReceivedMessage | ReceivedStatus]) -> None:
    if not messages:
        return
    with Session(get_engine()) as session, session.begin():
        lock_accounts(session, {message.account_id for message in messages})
        for message in messages:
            if isinstance(message, ReceivedMessage):
                stored = persist_message(session, message)
                if stored is not None and get_settings().ai_scheduling_enabled:
                    schedule(session, stored)
                continue
            callback = None
            if message.callback_id:
                try:
                    callback = str(UUID(message.callback_id))
                except ValueError:
                    pass  # Other applications may supply non-Bristo callback data.
            fingerprint = hashlib.sha256(
                json.dumps(
                    [
                        message.account_id,
                        message.external_id,
                        message.recipient,
                        message.status,
                        message.timestamp,
                        callback,
                    ]
                ).encode()
            ).hexdigest()
            if session.scalar(
                select(WhatsAppReceipt.id).where(
                    WhatsAppReceipt.fingerprint == fingerprint
                )
            ):
                continue
            receipt = WhatsAppReceipt(
                fingerprint=fingerprint,
                account_id=message.account_id,
                external_id=message.external_id,
                recipient=message.recipient,
                status=message.status,
                provider_timestamp=message.timestamp,
                callback_id=callback,
            )
            session.add(receipt)
            session.flush()
            apply_receipt(session, receipt)
