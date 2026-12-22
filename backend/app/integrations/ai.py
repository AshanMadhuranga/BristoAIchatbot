"""Provider contracts: semantic language/intent analysis and grounded draft generation."""

from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Language = Literal["en", "si", "ta", "si-Latn", "si-en", "ta-en", "unknown"]
Intent = Literal[
    "product_information",
    "general",
    "price",
    "availability",
    "order",
    "policy",
    "refund",
    "complaint",
    "sensitive",
    "unsupported",
]
Outcome = Literal[
    "answer",
    "clarification_required",
    "human_handoff",
    "insufficient_knowledge",
    "provider_error",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Understanding(StrictModel):
    language: Language
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    explicit_language: Language | None
    intent: Intent


class Citation(StrictModel):
    document_id: str = Field(min_length=1, max_length=36)
    chunk_id: str = Field(min_length=1, max_length=36)
    quote: str = Field(min_length=1, max_length=2000)


class Draft(StrictModel):
    outcome: Literal[
        "answer", "clarification_required", "human_handoff", "insufficient_knowledge"
    ]
    language: Language
    answer_text: str = Field(max_length=6000)
    citations: list[Citation] = Field(max_length=3)


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class ProviderResult[T]:
    value: T
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class ContextMessage:
    role: str
    text: str


@dataclass(frozen=True)
class Source:
    document_id: str
    chunk_id: str
    title: str
    content: str
    content_hash: str
    score: float
    revision_id: str | None = None
    manifest_hash: str | None = None
    facts: tuple[dict, ...] = ()
    valid_from: str | None = None
    valid_until: str | None = None


class AIProviderError(Exception):
    def __init__(self, code: str, retryable=False):
        # Codes are selected by adapters, never copied from provider responses.
        self.code, self.retryable = code, retryable
        super().__init__(code)


class AIProvider(Protocol):
    name: str
    model: str

    def analyze(
        self,
        context: list[ContextMessage],
        preferred: str | None,
        *,
        discovery: dict | None = None,
        catalogue: list | None = None,
    ) -> ProviderResult[Understanding]: ...
    def compose(
        self,
        context: list[ContextMessage],
        language: str,
        sources: list[Source],
        *,
        discovery: dict | None = None,
    ) -> ProviderResult[Draft]: ...


class EmbeddingProvider(Protocol):
    model: str

    def embed(self, text: str) -> ProviderResult[list[float]]: ...


class MockAIProvider:
    """Scripted test double, NOT a keyword detector or claim of language accuracy."""

    name = "mock"
    model = "scripted-v1"
    supports_discovery = True

    def __init__(self, understanding=None, draft=None, error=None):
        self.understanding = understanding or Understanding(
            language="unknown", confidence=0.0, explicit_language=None, intent="general"
        )
        self.draft, self.error = draft, error
        self.calls = []

    def analyze(self, context, preferred, *, discovery=None, catalogue=None):
        self.calls.append(("analyze", context, preferred))
        if self.error:
            raise self.error
        if catalogue is not None and type(self.understanding) is Understanding:
            from app.integrations.conversation import (
                ConversationUnderstanding,
                DiscoveryDelta,
            )

            return ProviderResult(
                ConversationUnderstanding(
                    **self.understanding.model_dump(),
                    discovery=DiscoveryDelta(
                        action="discover",
                        product_labels=[],
                        sku=None,
                        size_cm=None,
                        coating=None,
                        intended_use=None,
                        market=None,
                        constraints=None,
                        requested_information="general",
                        evidence=[],
                    ),
                )
            )
        return ProviderResult(self.understanding)

    def compose(self, context, language, sources, *, discovery=None):
        self.calls.append(("compose", context, language, sources))
        if self.error:
            raise self.error
        return ProviderResult(
            self.draft
            or Draft(
                outcome="insufficient_knowledge",
                language=language,
                answer_text="",
                citations=[],
            )
        )


class MockEmbeddingProvider:
    model = "fixture-embedding-v1"

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, text):
        if text not in self.vectors:
            raise AIProviderError("missing_embedding_fixture")
        return ProviderResult(list(self.vectors[text]))
