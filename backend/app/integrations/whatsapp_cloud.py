"""One HTTPS attempt only. Durable retries belong to the outbox worker."""

import re
from dataclasses import dataclass

import httpx

from app.core.config import Settings


@dataclass(frozen=True)
class SendResult:
    outcome: str
    provider_id: str | None = None
    error_code: str | None = None
    retry_after: int = 0


class WhatsAppCloud:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.transport = transport

    def send_text(
        self, account: str, recipient: str, body: str, callback: str
    ) -> SendResult:
        settings = self.settings
        if (
            not settings.whatsapp_outbound_enabled
            or not settings.whatsapp_access_token
            or not settings.whatsapp_access_token.get_secret_value()
            or not settings.meta_graph_api_version
            or account != settings.whatsapp_phone_number_id
            or not re.fullmatch(r"[0-9]{1,200}", account)
            or not re.fullmatch(r"[0-9]{1,20}", recipient)
            or recipient not in settings.whatsapp_test_recipients
        ):
            return SendResult("failed", error_code="configuration_or_recipient")
        url = f"https://graph.facebook.com/{settings.meta_graph_api_version}/{account}/messages"
        try:
            # TLS verification stays enabled. No redirects, environment proxy or automatic retries.
            with httpx.Client(
                timeout=httpx.Timeout(15, connect=5),
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                response = client.post(
                    url,
                    headers={
                        "Authorization": "Bearer "
                        + settings.whatsapp_access_token.get_secret_value(),
                    },
                    json={
                        "messaging_product": "whatsapp",
                        "recipient_type": "individual",
                        "to": recipient,
                        "type": "text",
                        "text": {"body": body},
                        "biz_opaque_callback_data": callback,
                    },
                )
        except (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout):
            return SendResult("retry", error_code="connection_unavailable")
        except httpx.HTTPError:
            # Write/read failures can happen after Meta has accepted the request.
            return SendResult("uncertain", error_code="transport_outcome_unknown")
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise TypeError
        except (ValueError, TypeError):
            return SendResult("uncertain", error_code="invalid_provider_response")
        if response.status_code == 200:
            try:
                identifier = data["messages"][0]["id"]
                if (
                    not isinstance(identifier, str)
                    or not 1 <= len(identifier) <= 255
                    or "\x00" in identifier
                ):
                    raise ValueError
            except (KeyError, IndexError, TypeError, ValueError):
                return SendResult("uncertain", error_code="missing_provider_id")
            return SendResult("sent", provider_id=identifier)
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        safe_code = (
            str(code)
            if isinstance(code, int) and 0 <= code < 10**12
            else "provider_rejected"
        )
        if (
            500 <= response.status_code
            or response.status_code < 400
            or response.status_code == 408
        ):
            return SendResult("uncertain", error_code=safe_code)
        if response.status_code == 429 or code in {4, 80007, 130429, 131056}:
            delay = response.headers.get("retry-after", "0")
            return SendResult(
                "retry",
                error_code=safe_code,
                retry_after=min(int(delay), 86400) if delay.isdigit() else 0,
            )
        # Auth, policy, recipient and validation failures need operator intervention.
        return SendResult("failed", error_code=safe_code)
