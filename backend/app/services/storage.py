import hashlib
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.integrations.storage import Storage
from app.models.domain import AuditLog, StorageObject

ALLOWED = {
    "product_image": {"image/png", "image/jpeg"},
    "knowledge": {"text/plain", "application/pdf"},
    "complaint": {"image/png", "image/jpeg", "text/plain", "application/pdf"},
}


def validate_upload(
    name: str, mime: str, purpose: str, content: bytes, limit: int
) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,199}", name) or ".." in name:
        raise ValueError("Unsafe filename")
    if purpose not in ALLOWED or mime not in ALLOWED[purpose]:
        raise ValueError("File type not allowed for purpose")
    if not content or len(content) > limit:
        raise ValueError("Invalid file size")
    signatures = {
        "image/png": b"\x89PNG\r\n\x1a\n",
        "image/jpeg": b"\xff\xd8\xff",
        "application/pdf": b"%PDF-",
    }
    if mime in signatures and not content.startswith(signatures[mime]):
        raise ValueError("Content does not match declared type")
    if mime == "text/plain":
        try:
            decoded = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Text must be UTF-8") from exc
        if any(ord(char) < 32 and char not in "\t\r\n" for char in decoded):
            raise ValueError("Invalid text content")


class StorageService:
    def __init__(self, session: Session, storage: Storage) -> None:
        self.session, self.storage = session, storage

    def upload(
        self,
        subject: str,
        name: str,
        mime: str,
        purpose: str,
        content: bytes,
        limit: int,
    ) -> StorageObject:
        validate_upload(name, mime, purpose, content, limit)
        key = uuid.uuid4().hex
        record = StorageObject(
            object_key=key,
            original_name=name,
            mime_type=mime,
            purpose=purpose,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            owner_subject=subject,
            is_test_data=True,
        )
        self.storage.put(key, content)
        try:
            self.session.add(record)
            self.session.flush()
            self.session.add(
                AuditLog(
                    actor_subject=subject,
                    action="storage.upload",
                    entity_type="storage",
                    entity_id=record.id,
                    is_test_data=True,
                )
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            self.storage.delete(key)
            raise
        return record

    def authorized(self, subject: str, identifier: uuid.UUID) -> StorageObject:
        record = self.session.get(StorageObject, identifier)
        if (
            record is None
            or record.deleted_at is not None
            or record.owner_subject != subject
        ):
            raise LookupError("File not found")
        return record

    def retrieve(
        self, subject: str, identifier: uuid.UUID
    ) -> tuple[StorageObject, bytes]:
        record = self.authorized(subject, identifier)
        return record, self.storage.read(record.object_key)

    def delete(self, subject: str, identifier: uuid.UUID) -> None:
        record = self.authorized(subject, identifier)
        record.deleted_at = datetime.now(UTC)
        self.session.add(
            AuditLog(
                actor_subject=subject,
                action="storage.delete",
                entity_type="storage",
                entity_id=record.id,
                is_test_data=True,
            )
        )
        self.session.commit()  # revoke access before attempting physical cleanup
        self.storage.delete(record.object_key)
