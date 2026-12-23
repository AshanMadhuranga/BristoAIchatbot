"""Bounded offline accounting. Estimates and simulated spend are not API usage."""

import json
import time

from pydantic import BaseModel, ConfigDict, Field

from app.integrations.ai import AIProviderError


class Limits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    requests: int = Field(default=1000, ge=1, le=100000)
    tokens: int = Field(default=1000000, ge=1, le=100000000)
    retries: int = Field(default=0, ge=0, le=3)
    seconds: float = Field(default=3600, gt=0, le=86400, allow_inf_nan=False)
    turn_seconds: float = Field(default=60, gt=0, le=3600, allow_inf_nan=False)
    spending_microusd: int = Field(default=1000000, ge=0, le=1000000000)
    microusd_per_token: int = Field(default=1, ge=0, le=1000000)


class LimitReached(AIProviderError):
    def __init__(self):
        super().__init__("evaluation_limit")


class Meter:
    def __init__(self, limits=None, clock=time.monotonic):
        self.limits = limits or Limits()
        self.clock = clock
        self.started = clock()
        self.turn_started = self.started
        self.calls = {"analysis": 0, "generation": 0, "embedding": 0}
        self.tokens = self.spend = self.retries = 0
        self.stopped = False
        self.stop_reason = None

    def stop(self, reason):
        self.stopped = True
        self.stop_reason = self.stop_reason or reason
        raise LimitReached()

    def check(self):
        if self.stopped:
            raise LimitReached()
        if self.clock() - self.started >= self.limits.seconds:
            self.stop("run_deadline")
        if self.clock() - self.turn_started >= self.limits.turn_seconds:
            self.stop("turn_deadline")

    def call(self, kind, payload, operation):
        attempts = 0
        while True:
            self.check()
            # Conservative byte-based input estimate plus bounded output reservation.
            tokens = (
                len(
                    json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
                )
                + 3
            ) // 4 + (0 if kind == "embedding" else 4000)
            spend = tokens * self.limits.microusd_per_token
            if sum(self.calls.values()) >= self.limits.requests:
                self.stop("request_limit")
            if self.tokens + tokens > self.limits.tokens:
                self.stop("token_limit")
            if self.spend + spend > self.limits.spending_microusd:
                self.stop("simulated_spending_limit")
            self.calls[kind] += 1
            self.tokens += tokens
            self.spend += spend
            try:
                result = operation()
                self.check()
                return result
            except AIProviderError as exc:
                if (
                    isinstance(exc, LimitReached)
                    or not exc.retryable
                    or attempts >= self.limits.retries
                ):
                    raise
                attempts += 1
                self.retries += 1

    def snapshot(self):
        return {
            "calls": dict(self.calls),
            "estimated_reserved_tokens": self.tokens,
            "simulated_spend_microusd": self.spend,
            "actual_paid_cost": 0,
            "retries": self.retries,
            "stopped": self.stopped,
            "stop_reason": self.stop_reason,
        }


class MeteredProvider:
    name = "mock"
    model = "m45b-offline-rules-v1"
    supports_discovery = True

    def __init__(self, provider, meter):
        self.provider, self.meter = provider, meter
        self.analyzed = False

    def analyze(self, context, preferred, **kwargs):
        result = self.meter.call(
            "analysis",
            [context, preferred, kwargs],
            lambda: self.provider.analyze(context, preferred, **kwargs),
        )
        self.analyzed = True
        return result

    def compose(self, context, language, sources, **kwargs):
        return self.meter.call(
            "generation",
            [context, language, sources, kwargs],
            lambda: self.provider.compose(context, language, sources, **kwargs),
        )


class MeteredEmbedding:
    def __init__(self, embedder, meter):
        self.embedder, self.meter = embedder, meter
        self.model = embedder.model

    def embed(self, text):
        return self.meter.call("embedding", text, lambda: self.embedder.embed(text))
