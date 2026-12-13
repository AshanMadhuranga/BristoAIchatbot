from hmac import compare_digest

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.integrations.whatsapp import parse_payload, valid_signature
from app.services.whatsapp import process_messages

router = APIRouter(prefix="/webhooks/whatsapp", tags=["whatsapp"])
MAX_BODY_BYTES = 1024 * 1024


@router.get("", response_class=PlainTextResponse)
def verify(request: Request) -> PlainTextResponse:
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")
    if (
        not mode
        or not token
        or not challenge
        or len(mode) > 32
        or len(token) > 512
        or len(challenge) > 1024
    ):
        # Framework validation errors can echo the submitted secret as input.
        raise HTTPException(422, "Invalid verification parameters")
    expected = get_settings().whatsapp_verify_token
    if not expected or not expected.get_secret_value():
        raise HTTPException(503, "Webhook not configured")
    if mode != "subscribe" or not compare_digest(
        token.encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(403, "Verification rejected")
    return PlainTextResponse(challenge, headers={"Cache-Control": "no-store"})


@router.post("")
async def receive(request: Request) -> dict[str, str]:
    settings = get_settings()
    secret = settings.meta_app_secret
    if (
        not secret
        or not secret.get_secret_value()
        or not settings.whatsapp_phone_number_id
        or not settings.database_url
    ):
        raise HTTPException(503, "Webhook not configured")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "Webhook payload too large")
        body.extend(chunk)
    raw = bytes(body)
    if not valid_signature(
        raw, request.headers.get("x-hub-signature-256"), secret.get_secret_value()
    ):
        raise HTTPException(403, "Signature rejected")
    try:
        messages = parse_payload(raw, settings.whatsapp_phone_number_id)
    except PermissionError:
        raise HTTPException(403, "Receiving number rejected") from None
    except ValueError:
        # Pydantic diagnostics contain customer input; never return/log them.
        raise HTTPException(400, "Invalid webhook payload") from None
    await run_in_threadpool(process_messages, messages)
    return {"status": "accepted"}
