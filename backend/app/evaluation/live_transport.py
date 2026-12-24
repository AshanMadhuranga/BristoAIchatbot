"""No traffic at import/construction: guarded physical transport runs in a child."""

import hashlib
import json
import multiprocessing
from threading import Lock

import httpx
from pydantic import SecretStr

from app.core.config import Settings
from app.evaluation.live_controls import LiveLedger
from app.evaluation.real_config import check_identity, offline_settings
from app.evaluation.real_dataset import marker
from app.evaluation.real_environment import engine_for
from app.evaluation.real_provider import MockSession


def _physical(connection, path, payload, key, seconds, project_id):
    """Only fixed OpenAI endpoints; never return raw exceptions or error bodies."""
    try:
        with (
            httpx.Client(
                transport=httpx.HTTPTransport(retries=0),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(seconds, connect=min(5, seconds)),
            ) as client,
            client.stream(
                "POST",
                "https://api.openai.com/v1/" + path,
                content=payload,
                headers={
                    "Authorization": "Bearer " + key,
                    "Content-Type": "application/json",
                    "OpenAI-Project": project_id,
                },
            ) as response,
        ):
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > 1024 * 1024:
                    raise ValueError
                if response.status_code == 200:
                    chunks.append(chunk)
            connection.send((response.status_code, b"".join(chunks)))
    except Exception:  # noqa: BLE001 -- no credentials, provider body or traceback
        connection.send((0, b""))
    finally:
        connection.close()


class PhysicalTransport:
    def __init__(self, key, ledger, environment):
        if type(ledger) is not LiveLedger or ledger.manifest.execution != "live":
            raise ValueError("Physical transport requires an authorized live ledger")
        self.ledger, self.environment = ledger, environment
        self.key, self.lock, self.process = key, Lock(), None
        self.cancelled, self.seconds, self.ticket = False, 0, None

    def arm(self, seconds, identifier, kind, payload):
        self.ledger.check()
        row = self.ledger.db.execute(
            "SELECT a.state,a.kind,a.input_reserved,a.output_reserved,s.stage FROM attempts a JOIN stage_attempts s ON s.attempt_id=a.id WHERE a.id=?",
            (identifier,),
        ).fetchone()
        encoded = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode()
        if (
            row is None
            or row[0] != "reserved"
            or row[1] != kind
            or row[2] != len(encoded) + 64
            or row[3] != payload.get("max_output_tokens", 0)
            or row[4] != self.ledger.stage
        ):
            raise ValueError(
                "A matching durable attempt must precede physical dispatch"
            )
        if kind == "responses" and (
            payload.get("store") is not False
            or payload.get("tools")
            or payload.get("background")
            or payload.get("text", {}).get("format", {}).get("strict") is not True
        ):
            raise ValueError("Only stateless structured factual requests permitted")
        engine = engine_for(self.environment)
        try:
            from sqlalchemy.orm import Session

            with Session(engine) as db:
                marker(db, ready=self.ledger.stage not in {"compatibility", "index"})
        finally:
            engine.dispose()
        monotonic_deadline, wall_deadline = self.ledger.deadline_bounds()
        now = self.ledger.clock()
        remaining = min(
            seconds, monotonic_deadline - now, wall_deadline - self.ledger.wall()
        )
        dispatch_deadline = now + remaining
        if remaining <= 0:
            self.ledger.stop("dispatch_deadline")
        self.ledger.db.execute(
            "INSERT INTO physical_dispatches VALUES(?,?)",
            (identifier, hashlib.sha256(encoded).hexdigest()),
        )
        with self.lock:
            self.cancelled, self.seconds = False, remaining
            self.deadline = dispatch_deadline
            self.wall_deadline = wall_deadline
            self.ticket = (kind, hashlib.sha256(encoded).hexdigest())

    def remaining(self):
        # No SQLite access in the transport worker; snapshots can only shorten.
        return min(
            self.deadline - self.ledger.clock(), self.wall_deadline - self.ledger.wall()
        )

    def cancel(self):
        with self.lock:
            self.cancelled = True
            self.ticket = None
            process = self.process
            if process is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=1)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=1)
                if not process.is_alive():
                    process.close()
                self.process = None

    def handle_request(self, request):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=False)
        try:
            with self.lock:
                body = json.dumps(
                    json.loads(request.content),
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode()
                expected = (
                    request.url.path.removeprefix("/v1/"),
                    hashlib.sha256(body).hexdigest(),
                )
                if self.cancelled or self.ticket != expected:
                    raise httpx.ReadTimeout("Cancelled evaluation request")
                remaining = self.remaining()
                if remaining <= 0:
                    raise httpx.ReadTimeout("Evaluation deadline before dispatch")
                self.ticket = (
                    None  # A reservation authorizes exactly one physical attempt.
                )
                process = context.Process(
                    target=_physical,
                    args=(
                        child,
                        request.url.path.removeprefix("/v1/"),
                        request.content,
                        self.key.get_secret_value(),
                        remaining,
                        self.ledger.authorization.project_id,
                    ),
                    daemon=True,
                )
                process.start()
                self.process = process
            child.close()
            remaining = self.remaining()
            if remaining <= 0 or not parent.poll(remaining):
                raise httpx.ReadTimeout("Evaluation request deadline")
            status, content = parent.recv()
            if self.remaining() <= 0:
                raise httpx.ReadTimeout("Evaluation deadline before result acceptance")
            if not status:
                raise httpx.TransportError("Evaluation transport failed")
            return httpx.Response(status, content=content)
        finally:
            parent.close()
            child.close()
            self.cancel()


class LiveSession(MockSession):
    """Reuse adapter/accounting interfaces; authorization precedes every attempt."""

    def __init__(
        self, ledger, environment, *, enabled=False, key=None, test_transport=None
    ):
        offline_settings()  # Global application/live/outbound flags stay disabled.
        if type(ledger) is not LiveLedger:
            raise ValueError("Bound live authorization ledger required")
        ledger.authorization.validate_run(
            ledger.manifest, ledger.path, ledger.stage, enabled=enabled
        )
        self.ledger, self.environment, self.profile = (
            ledger,
            environment,
            ledger.manifest.embedding_profile,
        )
        self.offline_only = ledger.manifest.execution == "mock-http-test"
        if self.offline_only:
            if type(test_transport) is not httpx.MockTransport:
                raise ValueError("Test manifests require mock HTTP")
            self.raw = test_transport
            key = SecretStr("fictional-live-control-test")
        else:
            if (
                test_transport is not None
                or type(key) is not SecretStr
                or not key.get_secret_value().strip()
            ):
                raise ValueError(
                    "Dedicated operator credential required for enabled paid execution"
                )
            self.raw = PhysicalTransport(key, ledger, environment)
        self.transport = httpx.MockTransport(self.handle)
        self.settings = Settings(
            _env_file=None,
            ai_provider="openai",
            ai_openai_enabled=True,
            ai_conversation_enabled=True,
            ai_knowledge_market="LK",
            ai_max_attempts=1,
            ai_max_output_tokens=ledger.manifest.output_tokens,
            ai_timeout_seconds=max(1, ledger.manifest.request_seconds),
            openai_model=ledger.manifest.model,
            openai_embedding_model=ledger.manifest.embedding_model,
            openai_api_key=key,
            whatsapp_outbound_enabled=False,
            ai_scheduling_enabled=False,
            ai_openai_synthetic_trial=False,
        )

    def authorize_context(self):
        self.ledger.authorization.validate_run(
            self.ledger.manifest, self.ledger.path, self.ledger.stage, enabled=True
        )
        engine = engine_for(self.environment)
        try:
            from sqlalchemy.orm import Session

            with Session(engine) as db:
                check_identity(db)
                marker(db, ready=self.ledger.stage not in {"compatibility", "index"})
        finally:
            engine.dispose()

    def handle(self, request):
        self.authorize_context()
        if (
            request.url.port not in {None, 443}
            or request.url.query
            or request.url.path not in {"/v1/responses", "/v1/embeddings"}
        ):
            raise ValueError("Only approved OpenAI endpoints permitted")
        payload = json.loads(request.content)
        if request.url.path == "/v1/responses":
            if payload.get("model") != self.ledger.manifest.model:
                raise ValueError("No model substitution")
            payload["reasoning"] = {"effort": self.ledger.manifest.reasoning_effort}
            request = httpx.Request(
                "POST",
                request.url,
                headers={
                    k: v
                    for k, v in request.headers.items()
                    if k.lower() != "content-length"
                },
                json=payload,
            )
        elif payload.get("dimensions") != 1536:
            raise ValueError("Approved 1536-dimensional profile required")
        try:
            return super().handle(request)
        finally:
            if not self.offline_only:
                self.raw.cancel()

    def before_dispatch(self, identifier, kind, payload):
        if not self.offline_only:
            self.raw.arm(self.ledger.remaining(), identifier, kind, payload)

    def validate_response(self, data, kind):
        expected = (
            self.ledger.manifest.model
            if kind == "responses"
            else self.ledger.manifest.embedding_model
        )
        if not isinstance(data, dict) or data.get("model") != expected:
            raise ValueError("Response model differs from exact approved model")
        usage = data.get("usage")
        if not isinstance(usage, dict):
            raise ValueError("Missing provider usage")  # noqa: TRY004 -- invalid wire response
        if kind == "responses" and (
            not isinstance(usage.get("input_tokens_details"), dict)
            or not isinstance(usage.get("output_tokens_details"), dict)
        ):
            raise ValueError("Missing cache/reasoning reconciliation details")
