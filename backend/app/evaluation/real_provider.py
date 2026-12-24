"""Accepted mock adapter wiring, shared by explicitly scoped live sessions."""

import hashlib
import json
import time
from queue import Empty, Queue
from threading import Thread

import httpx

from app.core.config import Settings
from app.evaluation.real_config import offline_settings
from app.integrations.ai import AIProviderError
from app.integrations.openai_ai import OpenAIEmbeddingProvider, OpenAIProvider


class MockSession:
    offline_only = True

    def __init__(self, ledger, transport):
        offline_settings()
        from app.evaluation.real_ledger import Ledger, Manifest

        if type(ledger) is not Ledger or type(ledger.manifest) is not Manifest:
            raise ValueError(
                "Offline mock sessions require the original offline ledger/profile"
            )
        if type(transport) is not httpx.MockTransport:
            raise ValueError("Only explicit mock HTTP transport is implemented")
        self.ledger, self.raw = ledger, transport
        self.transport = httpx.MockTransport(self.handle)
        self.profile = ledger.manifest.embedding_profile
        self.settings = Settings(
            _env_file=None,
            ai_provider="openai",
            ai_openai_enabled=True,
            ai_openai_synthetic_trial=False,
            ai_scheduling_enabled=False,
            whatsapp_outbound_enabled=False,
            ai_conversation_enabled=True,
            ai_knowledge_market="LK",
            ai_max_attempts=1,
            ai_max_output_tokens=ledger.manifest.output_tokens,
            ai_timeout_seconds=max(1, ledger.manifest.request_seconds),
            openai_model=ledger.manifest.model,
            openai_embedding_model=ledger.manifest.embedding_model,
            openai_api_key="fictional-offline-transport-only",
        )

    def handle(self, request):
        offline_settings()
        if (
            request.url.host != "api.openai.com"
            or request.url.scheme != "https"
            or request.method != "POST"
        ):
            raise ValueError("Unexpected mock request destination")
        kind = request.url.path.removeprefix("/v1/")
        payload = json.loads(request.content)
        if kind == "responses" and (
            payload.get("store") is not False
            or payload.get("tools")
            or payload.get("background")
        ):
            raise ValueError("Stateless structured requests only")
        identifier = self.ledger.reserve(kind, payload)
        if hasattr(self, "before_dispatch"):
            try:
                self.before_dispatch(identifier, kind, payload)
            except Exception:
                self.ledger.unknown(identifier)
                raise
        started = time.monotonic()
        queue = Queue(maxsize=1)

        def operation():
            try:
                response = self.raw.handle_request(request)
                response.read()
                if len(response.content) > 1024 * 1024:
                    raise AIProviderError("invalid_response")
                queue.put((response, None))
            except Exception as exc:  # noqa: BLE001 -- exception never exported
                queue.put((None, exc))

        # Only the offline handler runs here. No DB/ledger or subsequent request
        # is accessible through this worker. Late results are discarded.
        Thread(target=operation, daemon=True).start()
        try:
            response, error = queue.get(timeout=max(0.001, self.ledger.remaining()))
            elapsed = time.monotonic() - started
            if error:
                raise AIProviderError("transport")
            if response.status_code != 200:
                self.ledger.unknown(identifier, elapsed)
                return response
            embedding_key = (
                hashlib.sha256(
                    (self.profile + "\0" + payload["input"]).encode()
                ).hexdigest()
                if kind == "embeddings"
                else None
            )
            data = response.json()
            if hasattr(self, "validate_response"):
                self.validate_response(data, kind)
            self.ledger.finish(identifier, data, elapsed, embedding_key=embedding_key)
            return response
        except Empty:
            self.ledger.unknown(identifier, time.monotonic() - started)
            raise httpx.ReadTimeout(
                "Offline attempt deadline", request=request
            ) from None
        except Exception:
            self.ledger.unknown(identifier, time.monotonic() - started)
            raise


class RecordingProvider:
    name = "openai"
    supports_discovery = True

    def __init__(self, session):
        self.session = session
        self.model = session.ledger.manifest.model
        self.provider = OpenAIProvider(session.settings, transport=session.transport)
        self.analysis = None
        self.proposed = None
        self.timings = {}

    def analyze(self, *args, **kwargs):
        started = time.monotonic()
        try:
            result = self.provider.analyze(*args, **kwargs)
            self.analysis = result.value.model_dump(exclude={"discovery": {"evidence"}})
            return result
        finally:
            self.timings["understanding"] = time.monotonic() - started

    def compose(self, *args, **kwargs):
        started = time.monotonic()
        try:
            result = self.provider.compose(*args, **kwargs)
            self.proposed = result.value.model_dump()
            return result
        finally:
            self.timings["composition"] = time.monotonic() - started


class ProfileEmbedding:
    def __init__(self, session):
        from app.evaluation.live_transport import LiveSession

        if type(session) not in {MockSession, LiveSession}:
            raise ValueError(
                "Explicit mock or authorized live embedding session required"
            )
        self.session = session
        # Qualified session profiles distinguish real and synthetic vector spaces.
        self.model = session.profile
        self.provider = OpenAIEmbeddingProvider(
            session.settings, transport=session.transport
        )
        self.cache = {}
        self.cache_hits = 0
        self.seconds = 0

    def embed(self, body):
        key = hashlib.sha256((self.model + "\0" + body).encode()).hexdigest()
        if key not in self.cache:
            durable = self.session.ledger.cached_vector(key)
            if durable is not None:
                self.cache[key] = durable
        if key in self.cache:
            self.session.ledger.check()
            self.cache_hits += 1
            from app.integrations.ai import ProviderResult, Usage

            return ProviderResult(self.cache[key], Usage(0, 0))
        started = time.monotonic()
        try:
            result = self.provider.embed(body)
            self.cache[key] = result.value
            return result
        finally:
            self.seconds += time.monotonic() - started
