"""Meta wire format and authentication; no network calls or persistence."""

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[0-9]+$")]
MessageId = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^\x00]+$")]


def valid_signature(body: bytes, signature: str | None, secret: str) -> bool:
    if not signature or not re.fullmatch(r"sha256=[a-fA-F0-9]{64}", signature):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature[7:].lower(), expected)


class WireModel(BaseModel):
    # Meta may add fields; validate the fields used here without rejecting additions.
    model_config = ConfigDict(extra="ignore", strict=True)


class Text(WireModel):
    body: str = Field(min_length=1, max_length=32768, pattern=r"^[^\x00]*$")


class Incoming(WireModel):
    id: MessageId
    sender: Identifier = Field(alias="from")
    type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z_]+$")
    timestamp: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    text: Text | None = None

    @model_validator(mode="after")
    def require_text(self):
        if self.type == "text" and self.text is None:
            raise ValueError("Missing text")
        return self


class Status(WireModel):
    id: MessageId
    status: str = Field(min_length=1, max_length=64)
    timestamp: str = Field(pattern=r"^[0-9]{1,20}$")
    recipient_id: Identifier
    biz_opaque_callback_data: str | None = Field(default=None, max_length=512)


class Metadata(WireModel):
    phone_number_id: Identifier


class Value(WireModel):
    messaging_product: Literal["whatsapp"]
    metadata: Metadata
    messages: list[Incoming] = Field(default_factory=list, max_length=100)
    statuses: list[Status] = Field(default_factory=list, max_length=100)


class Change(WireModel):
    field: Literal["messages"]
    value: Value


class Entry(WireModel):
    id: Identifier
    changes: list[Change] = Field(min_length=1, max_length=100)


class Payload(WireModel):
    object: Literal["whatsapp_business_account"]
    entry: list[Entry] = Field(min_length=1, max_length=100)


@dataclass(frozen=True)
class ReceivedMessage:
    account_id: str
    external_id: str
    sender: str
    body: str
    provider_timestamp: datetime | None = None


def inbound_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=int(value))
    except OverflowError:
        raise ValueError("Invalid inbound timestamp") from None


@dataclass(frozen=True)
class ReceivedStatus:
    account_id: str
    external_id: str
    recipient: str
    status: str
    timestamp: str
    callback_id: str | None = None


def parse_payload(
    body: bytes, phone_number_id: str
) -> list[ReceivedMessage | ReceivedStatus]:
    payload = Payload.model_validate_json(body)
    messages = []
    for entry in payload.entry:
        for change in entry.changes:
            value = change.value
            if value.metadata.phone_number_id != phone_number_id:
                raise PermissionError("Unexpected receiving number")
            for message in value.messages:
                messages.append(
                    ReceivedMessage(
                        account_id=phone_number_id,
                        external_id=message.id,
                        sender=message.sender,
                        provider_timestamp=inbound_time(message.timestamp),
                        body=message.text.body
                        if message.type == "text"
                        else f"[Unsupported WhatsApp message: {message.type}]",
                    )
                )
            for status in value.statuses:
                if status.status in {"sent", "delivered", "read", "failed"}:
                    messages.append(
                        ReceivedStatus(
                            phone_number_id,
                            status.id,
                            status.recipient_id,
                            status.status,
                            status.timestamp,
                            status.biz_opaque_callback_data,
                        )
                    )
    if len(messages) > 100:
        raise ValueError("Too many messages")
    return messages
