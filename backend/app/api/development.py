from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.access import require_development_access
from app.core.config import get_settings
from app.core.database import get_session
from app.integrations.storage import get_storage
from app.models.domain import (
    Conversation,
    Customer,
    KnowledgeDocument,
    Product,
    SupportTicket,
)
from app.repositories.domain import Repository
from app.services.storage import StorageService

SessionDependency = Annotated[Session, Depends(get_session)]

router = APIRouter(prefix="/dev", tags=["development-only"])
RESOURCES = {
    "customers": Customer,
    "conversations": Conversation,
    "products": Product,
    "tickets": SupportTicket,
    "knowledge": KnowledgeDocument,
}


@router.get("/records/{resource}")
def records(
    resource: str,
    *,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    subject: str = Depends(require_development_access),
    session: SessionDependency,
) -> dict:
    if resource not in RESOURCES:
        raise HTTPException(404, "Resource not found")
    items = Repository(session, RESOURCES[resource]).page(offset, limit)
    return {
        "items": [
            {"id": str(item.id), "is_test_data": item.is_test_data} for item in items
        ],
        "offset": offset,
        "limit": limit,
    }


@router.post("/files", status_code=201)
async def upload(
    request: Request,
    *,
    filename: str = Query(..., max_length=200),
    purpose: str = Query(...),
    subject: str = Depends(require_development_access),
    session: SessionDependency,
) -> dict:
    limit = get_settings().storage_max_bytes
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise HTTPException(413, "File too large")
        content.extend(chunk)
    try:
        record = StorageService(session, get_storage()).upload(
            subject,
            filename,
            request.headers.get("content-type", "").split(";")[0],
            purpose,
            bytes(content),
            limit,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "id": str(record.id),
        "size_bytes": record.size_bytes,
        "mime_type": record.mime_type,
    }


@router.get("/files/{identifier}")
def download(
    identifier: UUID,
    *,
    subject: str = Depends(require_development_access),
    session: SessionDependency,
) -> Response:
    try:
        record, content = StorageService(session, get_storage()).retrieve(
            subject, identifier
        )
    except (LookupError, FileNotFoundError) as exc:
        raise HTTPException(404, "File not found") from exc
    return Response(
        content,
        media_type=record.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{record.original_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.delete("/files/{identifier}", status_code=204)
def delete(
    identifier: UUID,
    *,
    subject: str = Depends(require_development_access),
    session: SessionDependency,
) -> Response:
    try:
        StorageService(session, get_storage()).delete(subject, identifier)
    except LookupError as exc:
        raise HTTPException(404, "File not found") from exc
    return Response(status_code=204)
