"""Crash-durable attempt reservations independent of conversation transactions."""

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.integrations.ai import AIProviderError


class EvaluationStopped(AIProviderError):
    def __init__(self):
        super().__init__("evaluation_limit")


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: str = "m45c-offline-v1"
    model: str = Field(default="fictional-offline-model", min_length=1, max_length=100)
    embedding_model: str = Field(
        default="fictional-offline-embedding", min_length=1, max_length=100
    )
    dimensions: int = Field(default=1536, ge=1536, le=1536)
    preprocessing: str = "exact-approved-content-v1"
    tokenizer: str = "utf8-upper-bound-v1"
    pricing_version: str = "unapproved-simulation-v1"
    paid_approved: bool = False
    input_microusd_per_million: int = Field(default=1000000, ge=0, le=1000000000)
    output_microusd_per_million: int = Field(default=5000000, ge=0, le=1000000000)
    embedding_microusd_per_million: int = Field(default=20000, ge=0, le=1000000000)
    attempts: int = Field(default=400, ge=1, le=10000)
    tokens: int = Field(default=4000000, ge=1, le=100000000)
    spending_microusd: int = Field(default=5000000, ge=1, le=100000000)
    input_tokens: int = Field(default=16384, ge=64, le=65536)
    output_tokens: int = Field(default=4096, ge=256, le=4096)
    embedding_tokens: int = Field(default=8192, ge=1, le=8192)
    retries: int = Field(default=0, ge=0, le=0)
    seconds: float = Field(default=2700, gt=0, le=86400, allow_inf_nan=False)
    turn_seconds: float = Field(default=60, gt=0, le=3600, allow_inf_nan=False)
    request_seconds: float = Field(default=20, gt=0, le=60, allow_inf_nan=False)
    admission_percent: int = Field(default=80, ge=1, le=80)

    @model_validator(mode="after")
    def consistent(self):
        if self.paid_approved or self.tokenizer != "utf8-upper-bound-v1":
            raise ValueError("Paid activation/model tokenizer is not implemented")
        if not self.request_seconds <= self.turn_seconds <= self.seconds:
            raise ValueError("Request <= turn <= run deadline required")
        largest = self.input_tokens + self.output_tokens
        bound = self.cost("responses", self.input_tokens, self.output_tokens)
        if (
            self.tokens < max(largest, self.embedding_tokens)
            or bound > self.admitted_spend
        ):
            raise ValueError("Limits cannot admit even one maximum response request")
        return self

    @property
    def admitted_spend(self):
        return self.spending_microusd * self.admission_percent // 100

    def cost(self, kind, incoming, outgoing=0):
        rate = (
            self.embedding_microusd_per_million
            if kind == "embeddings"
            else self.input_microusd_per_million
        )
        return (
            incoming * rate + outgoing * self.output_microusd_per_million + 999999
        ) // 1000000

    @property
    def digest(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    @property
    def embedding_profile(self):
        body = [self.embedding_model, self.dimensions, self.preprocessing, "mock-http"]
        return (
            "offline-http:" + hashlib.sha256(json.dumps(body).encode()).hexdigest()[:32]
        )

    def capacity(self, turns=45, indexing=61):
        per_turn_tokens = (
            2 * (self.input_tokens + self.output_tokens) + 4 * self.embedding_tokens
        )
        per_turn_cost = 2 * self.cost(
            "responses", self.input_tokens, self.output_tokens
        ) + 4 * self.cost("embeddings", self.embedding_tokens)
        needed = {
            "attempts": 6 * turns + indexing,
            "tokens": per_turn_tokens * turns + indexing * self.embedding_tokens,
            "microusd": per_turn_cost * turns
            + indexing * self.cost("embeddings", self.embedding_tokens),
        }
        return {
            "worst_case": needed,
            "all_work_fits": needed["attempts"] <= self.attempts
            and needed["tokens"] <= self.tokens
            and needed["microusd"] <= self.admitted_spend,
            "note": "Caps stop work; they do not promise completion. Indexing and chat share this ledger.",
        }


class Ledger:
    def __init__(self, path, manifest, *, clock=time.monotonic, wall=time.time):
        self.path, self.manifest, self.clock, self.wall = (
            Path(path),
            manifest,
            clock,
            wall,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = open(str(self.path) + ".lock", "a+b")  # noqa: SIM115 -- owned until close/crash
        try:
            self.lock.seek(0)
            if self.lock.read(1) == b"":
                self.lock.write(b"0")
                self.lock.flush()
            self.lock.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise ValueError(
                "Evaluation ledger already owned by another process"
            ) from None
        self.db = sqlite3.connect(self.path, isolation_level=None)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL, started REAL NOT NULL, stopped TEXT)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY, kind TEXT, input_reserved INTEGER, output_reserved INTEGER, cost_reserved INTEGER, state TEXT, input_actual INTEGER, output_actual INTEGER, cost_actual INTEGER, seconds REAL)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS usage_details (attempt_id INTEGER PRIMARY KEY, cached_input INTEGER, reasoning_output INTEGER)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS embedding_cache (profile TEXT, cache_key TEXT, vector TEXT NOT NULL, PRIMARY KEY(profile,cache_key))"
            )
            self.db.execute(
                "INSERT OR IGNORE INTO run VALUES(1,?,?,NULL)",
                (manifest.digest, wall()),
            )
            row = self.db.execute(
                "SELECT digest, started FROM run WHERE id=1"
            ).fetchone()
            if row[0] != manifest.digest:
                raise ValueError(
                    "Existing ledger manifest differs; never reset its budget"
                )
            # A crashed attempt may have reached the provider. Keep its reservation.
            self.db.execute(
                "UPDATE attempts SET state='unknown' WHERE state='reserved'"
            )
            if self.db.execute(
                "SELECT count(*) FROM attempts WHERE state='unknown'"
            ).fetchone()[0]:
                self.db.execute(
                    "UPDATE run SET stopped=coalesce(stopped,'unknown_usage') WHERE id=1"
                )
            self.started = clock() - max(0, wall() - row[1])
            self.turn_started = clock()
        except Exception:
            self.close()
            raise

    def close(self):
        if hasattr(self, "db"):
            self.db.close()
        self.lock.close()

    def stop(self, reason):
        self.db.execute(
            "UPDATE run SET stopped=coalesce(stopped,?) WHERE id=1", (reason,)
        )
        raise EvaluationStopped()

    def remaining(self):
        return min(
            self.manifest.request_seconds,
            self.manifest.seconds - (self.clock() - self.started),
            self.manifest.turn_seconds - (self.clock() - self.turn_started),
        )

    def check(self):
        if self.db.execute("SELECT stopped FROM run WHERE id=1").fetchone()[0]:
            raise EvaluationStopped()
        if self.clock() - self.started >= self.manifest.seconds:
            self.stop("run_deadline")
        if self.clock() - self.turn_started >= self.manifest.turn_seconds:
            self.stop("turn_deadline")

    def begin_turn(self):
        self.turn_started = self.clock()
        self.check()

    def reserve(self, kind, payload):
        self.check()
        if kind not in {"responses", "embeddings"}:
            raise ValueError("Endpoint not permitted")
        expected_model = (
            self.manifest.model
            if kind == "responses"
            else self.manifest.embedding_model
        )
        if payload.get("model") != expected_model:
            raise ValueError("Model outside unapproved offline manifest")
        # Conservative bound for byte-level tokenizers, not byte/4. Includes schema.
        incoming = (
            len(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            + 64
        )
        outgoing = payload.get("max_output_tokens", 0)
        if (
            type(outgoing) is not int
            or outgoing < 0
            or outgoing > self.manifest.output_tokens
        ):
            raise ValueError("Output reservation outside manifest")
        if kind == "responses" and outgoing != self.manifest.output_tokens:
            raise ValueError("Exact output cap required")
        if incoming > (
            self.manifest.input_tokens
            if kind == "responses"
            else self.manifest.embedding_tokens
        ):
            self.stop("input_limit")
        price = self.manifest.cost(kind, incoming, outgoing)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            count, tokens, cost = self.db.execute(
                "SELECT count(*), coalesce(sum(coalesce(input_actual,input_reserved)+coalesce(output_actual,output_reserved)),0), coalesce(sum(coalesce(cost_actual,cost_reserved)),0) FROM attempts"
            ).fetchone()
            reason = (
                "attempt_limit"
                if count >= self.manifest.attempts
                else "token_limit"
                if tokens + incoming + outgoing > self.manifest.tokens
                else "spending_limit"
                if cost + price > self.manifest.admitted_spend
                else None
            )
            if reason:
                self.db.execute("UPDATE run SET stopped=? WHERE id=1", (reason,))
                self.db.execute("COMMIT")
                raise EvaluationStopped()
            identifier = self.db.execute(
                "INSERT INTO attempts(kind,input_reserved,output_reserved,cost_reserved,state) VALUES(?,?,?,?,'reserved')",
                (kind, incoming, outgoing, price),
            ).lastrowid
            self.db.execute("COMMIT")
            return identifier
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def finish(self, identifier, data, seconds, *, embedding_key=None):
        row = self.db.execute(
            "SELECT kind,input_reserved,output_reserved FROM attempts WHERE id=? AND state='reserved'",
            (identifier,),
        ).fetchone()
        if row is None:
            raise ValueError("Attempt is not pending")
        usage = data.get("usage", {}) if isinstance(data, dict) else {}
        incoming = (
            usage.get("input_tokens", usage.get("prompt_tokens"))
            if isinstance(usage, dict)
            else None
        )
        outgoing = (
            usage.get("output_tokens", 0 if row[0] == "embeddings" else None)
            if isinstance(usage, dict)
            else None
        )
        valid = all(type(v) is int and v >= 0 for v in (incoming, outgoing))
        if not valid:
            self.unknown(identifier, seconds)
            self.stop("unknown_usage")
        if incoming > row[1] or outgoing > row[2]:
            self.unknown(identifier, seconds)
            self.stop("usage_exceeded_reservation")
        cached = (
            usage.get("input_tokens_details", {}).get("cached_tokens")
            if isinstance(usage.get("input_tokens_details"), dict)
            else None
        )
        reasoning = (
            usage.get("output_tokens_details", {}).get("reasoning_tokens")
            if isinstance(usage.get("output_tokens_details"), dict)
            else None
        )
        for value, total in ((cached, incoming), (reasoning, outgoing)):
            if value is not None and (
                type(value) is not int or not 0 <= value <= total
            ):
                self.unknown(identifier, seconds)
                self.stop("invalid_usage_details")
        self.db.execute(
            "INSERT INTO usage_details VALUES(?,?,?)", (identifier, cached, reasoning)
        )
        cached_vector = None
        if embedding_key is not None and row[0] == "embeddings":
            from app.models.vector import validate_vector

            try:
                cached_vector = validate_vector(data["data"][0]["embedding"])
            except (KeyError, TypeError, IndexError, ValueError):
                pass  # Usage remains charged; the adapter rejects invalid vectors.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute(
                "UPDATE attempts SET state='complete',input_actual=?,output_actual=?,cost_actual=?,seconds=? WHERE id=?",
                (
                    incoming,
                    outgoing,
                    self.manifest.reconciled_cost(row[0], incoming, outgoing, cached)
                    if hasattr(self.manifest, "reconciled_cost")
                    else self.manifest.cost(row[0], incoming, outgoing),
                    seconds,
                    identifier,
                ),
            )
            if cached_vector is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO embedding_cache VALUES(?,?,?)",
                    (
                        self.manifest.embedding_profile,
                        embedding_key,
                        json.dumps(cached_vector),
                    ),
                )
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        self.check()

    def cached_vector(self, key):
        self.check()
        row = self.db.execute(
            "SELECT vector FROM embedding_cache WHERE profile=? AND cache_key=?",
            (self.manifest.embedding_profile, key),
        ).fetchone()
        if row is None:
            return None
        from app.models.vector import validate_vector

        return validate_vector(json.loads(row[0]))

    def unknown(self, identifier, seconds=0):
        self.db.execute(
            "UPDATE attempts SET state='unknown',seconds=? WHERE id=? AND state='reserved'",
            (seconds, identifier),
        )
        self.db.execute(
            "UPDATE run SET stopped=coalesce(stopped,'unknown_usage') WHERE id=1"
        )

    def snapshot(self):
        columns = [
            "id",
            "kind",
            "input_reserved",
            "output_reserved",
            "cost_reserved",
            "state",
            "input_actual",
            "output_actual",
            "cost_actual",
            "seconds",
        ]
        rows = [
            dict(zip(columns, r, strict=True))
            for r in self.db.execute("SELECT * FROM attempts ORDER BY id")
        ]
        for attempt in rows:
            details = self.db.execute(
                "SELECT cached_input,reasoning_output FROM usage_details WHERE attempt_id=?",
                (attempt["id"],),
            ).fetchone()
            attempt["cached_input_tokens"] = details[0] if details else None
            attempt["reasoning_output_tokens"] = details[1] if details else None
        return {
            "mode": "offline_mock_http_not_paid_accuracy",
            "manifest_digest": self.manifest.digest,
            "paid_approved": False,
            "actual_paid_cost": 0,
            "simulated_reconciled_microusd": sum(r["cost_actual"] or 0 for r in rows),
            "unknown_reserved_microusd": sum(
                r["cost_reserved"] for r in rows if r["state"] != "complete"
            ),
            "stop_reason": self.db.execute(
                "SELECT stopped FROM run WHERE id=1"
            ).fetchone()[0],
            "attempts": rows,
            "capacity": self.manifest.capacity(),
        }
