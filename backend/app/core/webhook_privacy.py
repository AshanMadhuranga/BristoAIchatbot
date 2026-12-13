"""Strip verification query strings before ASGI server access logging."""


class WebhookQueryPrivacy:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def sanitized_send(message):
            if (
                message["type"] == "http.response.start"
                and scope.get("path") == "/api/v1/webhooks/whatsapp"
            ):
                scope["query_string"] = b""
            await send(message)

        await self.app(scope, receive, sanitized_send)
