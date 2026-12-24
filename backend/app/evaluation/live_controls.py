"""Explicit operator receipts and cumulative, stage-bound paid attempt admission."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.evaluation.knowledge import bundle_digest
from app.evaluation.real_ledger import Ledger, Manifest

Stage = Literal["compatibility", "index", "smoke", "pilot", "benchmark"]


class LiveManifest(Manifest):
    version: str = "m45d-live-v1"
    execution: Literal["live", "mock-http-test"] = "live"
    model: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9._:-]+$")
    embedding_model: str = Field(
        min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9._:-]+$"
    )
    tokenizer: Literal["utf8-upper-bound-v1"] = "utf8-upper-bound-v1"
    tokenizer_model: str = Field(min_length=1, max_length=100)
    tokenizer_reviewed: bool = False
    pricing_version: str = Field(min_length=1, max_length=100)
    pricing_source: str = "https://developers.openai.com/api/docs/pricing"
    pricing_reviewed: bool = False
    input_microusd_per_million: int = Field(ge=1, le=1000000000)
    cached_input_microusd_per_million: int = Field(ge=0, le=1000000000)
    input_reservation_microusd_per_million: int = Field(ge=1, le=1000000000)
    output_microusd_per_million: int = Field(ge=1, le=1000000000)
    embedding_microusd_per_million: int = Field(ge=1, le=1000000000)
    reasoning_effort: Literal["none", "low", "medium"] = "none"
    schema_reviewed: bool = False

    @model_validator(mode="after")
    def consistent(self):
        if not self.request_seconds <= self.turn_seconds <= self.seconds:
            raise ValueError("Ordered request/turn/run deadlines required")
        if self.input_reservation_microusd_per_million < max(
            self.input_microusd_per_million, self.cached_input_microusd_per_million
        ):
            raise ValueError("Reservation rate must cover all approved input charges")
        if (
            self.tokens < self.input_tokens + self.output_tokens
            or self.cost("responses", self.input_tokens, self.output_tokens)
            > self.admitted_spend
        ):
            raise ValueError("Manifest cannot admit one maximum response")
        return self

    def cost(self, kind, incoming, outgoing=0):
        rate = (
            self.embedding_microusd_per_million
            if kind == "embeddings"
            else self.input_reservation_microusd_per_million
        )
        return (
            incoming * rate + outgoing * self.output_microusd_per_million + 999999
        ) // 1000000

    def reconciled_cost(self, kind, incoming, outgoing, cached):
        if kind == "embeddings":
            return self.cost(kind, incoming)
        # Unknown cache-write split remains conservatively priced at the reserve
        # rate; the provider invoice, not this local estimate, is authoritative.
        return (
            (incoming - (cached or 0)) * self.input_reservation_microusd_per_million
            + (cached or 0) * self.cached_input_microusd_per_million
            + outgoing * self.output_microusd_per_million
            + 999999
        ) // 1000000

    @property
    def embedding_profile(self):
        digest = hashlib.sha256(
            json.dumps(
                [
                    self.embedding_model,
                    self.dimensions,
                    self.preprocessing,
                    self.tokenizer,
                    self.tokenizer_model,
                ]
            ).encode()
        ).hexdigest()[:32]
        return (
            "openai-live:" if self.execution == "live" else "live-test-http:"
        ) + digest


class StageLimit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    attempts: int = Field(ge=1, le=10000)
    tokens: int = Field(ge=1, le=100000000)
    spending_microusd: int = Field(ge=1, le=100000000)
    seconds: float = Field(gt=0, le=86400, allow_inf_nan=False)


class Authorization(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    authorization_id: str = Field(
        min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$"
    )
    approved: bool = False
    approved_by: str = Field(min_length=1, max_length=100)
    project_id: str = Field(
        min_length=1, max_length=100, pattern=r"^proj_[a-zA-Z0-9_-]+$"
    )
    manifest_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    dataset_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    target: Literal["127.0.0.1:5547/bristo_m45c_eval"] = (
        "127.0.0.1:5547/bristo_m45c_eval"
    )
    ledger_path: str
    not_before: datetime
    expires_at: datetime
    stages: dict[Stage, StageLimit]

    @model_validator(mode="after")
    def bounded(self):
        if (
            not self.stages
            or self.not_before.tzinfo is None
            or self.expires_at.tzinfo is None
            or not 0 < (self.expires_at - self.not_before).total_seconds() <= 86400
        ):
            raise ValueError("Finite timezone-aware authorization window required")
        if not Path(self.ledger_path).is_absolute():
            raise ValueError("One explicit absolute cumulative ledger path required")
        return self

    @property
    def digest(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    def validate_run(self, manifest, path, stage, *, enabled=False, now=None):
        now = now or datetime.now(UTC)
        if not enabled or not self.approved or not manifest.paid_approved:
            raise ValueError(
                "Explicit paid authorization and enable confirmation required"
            )
        if (
            self.approved_by == "UNAPPROVED"
            or "operator_must" in self.project_id
            or manifest.pricing_version.upper().startswith("PROPOSED")
            or "operator-must" in manifest.tokenizer_model
        ):
            raise ValueError("Proposal placeholders are not execution approval")
        if not all(
            (
                manifest.tokenizer_reviewed,
                manifest.pricing_reviewed,
                manifest.schema_reviewed,
            )
        ):
            raise ValueError("Model schema, tokenizer and rate card must be reviewed")
        if (
            self.manifest_digest != manifest.digest
            or self.dataset_digest != bundle_digest()
            or Path(self.ledger_path).resolve() != Path(path).resolve()
        ):
            raise ValueError("Authorization does not bind this manifest/dataset/ledger")
        if not self.not_before <= now < self.expires_at or stage not in self.stages:
            raise ValueError("Expired, premature or unapproved evaluation stage")
        if (
            sum(v.attempts for v in self.stages.values()) > manifest.attempts
            or sum(v.tokens for v in self.stages.values()) > manifest.tokens
            or sum(v.spending_microusd for v in self.stages.values())
            > manifest.admitted_spend
        ):
            raise ValueError("Stage ceilings exceed cumulative authorized admission")


class LiveLedger(Ledger):
    def __init__(
        self, path, manifest, authorization, stage, *, enabled=False, **kwargs
    ):
        if type(manifest) is not LiveManifest:
            raise ValueError("Exact live manifest required")
        authorization.validate_run(manifest, path, stage, enabled=enabled)
        self.authorization, self.stage = authorization, stage
        super().__init__(path, manifest, **kwargs)
        try:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS authorization (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL)"
            )
            self.db.execute(
                "INSERT OR IGNORE INTO authorization VALUES(1,?)",
                (authorization.digest,),
            )
            if (
                self.db.execute("SELECT digest FROM authorization").fetchone()[0]
                != authorization.digest
            ):
                raise ValueError("Cumulative authorization cannot be replaced")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS stage_attempts (attempt_id INTEGER PRIMARY KEY, stage TEXT NOT NULL)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS stage_clocks (stage TEXT PRIMARY KEY, started REAL NOT NULL)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS physical_dispatches (attempt_id INTEGER PRIMARY KEY, payload_digest TEXT NOT NULL)"
            )
            self.db.execute(
                "INSERT OR IGNORE INTO stage_clocks VALUES(?,?)", (stage, self.wall())
            )
        except Exception:
            self.close()
            raise

    def check(self):
        super().check()
        if (
            self.db.execute("SELECT digest FROM authorization WHERE id=1").fetchone()[0]
            != self.authorization.digest
        ):
            self.stop("authorization_changed")
        if (
            self.wall()
            < self.db.execute("SELECT started FROM run WHERE id=1").fetchone()[0]
        ):
            self.stop("clock_regressed")
        self.authorization.validate_run(
            self.manifest,
            self.path,
            self.stage,
            enabled=True,
            now=datetime.fromtimestamp(self.wall(), UTC),
        )
        if hasattr(self, "stage"):
            started = self.db.execute(
                "SELECT started FROM stage_clocks WHERE stage=?", (self.stage,)
            ).fetchone()
            if (
                started
                and self.wall() - started[0]
                >= self.authorization.stages[self.stage].seconds
            ):
                self.stop("stage_deadline")

    def deadline_bounds(self):
        """Main-thread snapshot: monotonic request/run/turn and wall-clock grants."""
        started = self.db.execute(
            "SELECT started FROM stage_clocks WHERE stage=?", (self.stage,)
        ).fetchone()[0]
        monotonic = min(
            self.started + self.manifest.seconds,
            self.turn_started + self.manifest.turn_seconds,
            getattr(self, "attempt_started", self.clock())
            + self.manifest.request_seconds,
        )
        wall = min(
            self.authorization.expires_at.timestamp(),
            started + self.authorization.stages[self.stage].seconds,
        )
        return monotonic, wall

    def remaining(self):
        monotonic, wall = self.deadline_bounds()
        return min(monotonic - self.clock(), wall - self.wall())

    def reserve(self, kind, payload):
        self.check()
        if self.stage == "index" and kind != "embeddings":
            raise ValueError("Index authorization excludes inference")
        incoming = (
            len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
            + 64
        )
        outgoing = payload.get("max_output_tokens", 0)
        count, tokens, cost = self.db.execute(
            "SELECT count(*),coalesce(sum(coalesce(a.input_actual,a.input_reserved)+coalesce(a.output_actual,a.output_reserved)),0),coalesce(sum(coalesce(a.cost_actual,a.cost_reserved)),0) FROM attempts a JOIN stage_attempts s ON s.attempt_id=a.id WHERE s.stage=?",
            (self.stage,),
        ).fetchone()
        limit = self.authorization.stages[self.stage]
        if (
            count >= limit.attempts
            or tokens + incoming + outgoing > limit.tokens
            or cost + self.manifest.cost(kind, incoming, outgoing)
            > limit.spending_microusd
        ):
            self.stop("stage_limit")
        identifier = super().reserve(kind, payload)
        self.db.execute(
            "INSERT INTO stage_attempts VALUES(?,?)", (identifier, self.stage)
        )
        self.attempt_started = self.clock()
        return identifier

    def snapshot(self):
        result = super().snapshot()
        result.update(
            authorization_id=self.authorization.authorization_id,
            stage=self.stage,
            paid_approved=self.manifest.execution == "live",
            mode="controlled_live_evaluation"
            if self.manifest.execution == "live"
            else "controlled_live_mock_http",
            actual_paid_cost=None if self.manifest.execution == "live" else 0,
        )
        result["provider_reconciled_estimate_microusd"] = result.pop(
            "simulated_reconciled_microusd"
        )
        return result
