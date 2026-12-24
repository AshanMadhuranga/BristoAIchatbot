"""Versioned semantic discovery and conservative factual composition contracts."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.integrations.ai import Draft, StrictModel, Understanding

Information = Literal[
    "specifications",
    "warranty",
    "price",
    "delivery",
    "returns",
    "care",
    "cooking",
    "comparison",
    "availability",
    "order",
    "complaint",
    "general",
]

Predicate = Literal[
    "size_cm",
    "coating",
    "warranty_months",
    "price",
    "returns_days",
    "delivery_available",
    "care",
    "cooking",
    "induction_compatible",
    "dishwasher_safe",
]


class PreferenceEvidence(StrictModel):
    field: Literal[
        "product",
        "size",
        "coating",
        "intended_use",
        "constraints",
        "requested_information",
        "language",
        "market",
    ]
    quote: str = Field(min_length=1, max_length=160)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


class DiscoveryDelta(StrictModel):
    action: Literal[
        "discover", "refine", "follow_up", "switch", "new_topic", "greeting", "closing"
    ]
    product_labels: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        max_length=2
    )
    sku: str | None = Field(max_length=80)
    size_cm: float | None = Field(gt=0, le=200, allow_inf_nan=False)
    coating: str | None = Field(max_length=80)
    intended_use: Literal["frying", "curry", "hoppers", "general_cooking"] | None
    market: str | None = Field(min_length=1, max_length=32)
    constraints: (
        list[
            Literal[
                "induction_required",
                "dishwasher_required",
                "budget_sensitive",
                "damaged_coating",
            ]
        ]
        | None
    ) = Field(max_length=4)
    constraints_action: Literal["add", "remove", "replace"]
    requested_predicates: list[Predicate] | None = Field(max_length=3)
    # Incoming delta only: null/omitted means retain the current request.
    # Stored discovery state always resolves this to a concrete Information.
    requested_information: Information | None
    evidence: list[PreferenceEvidence] = Field(max_length=7)

    @model_validator(mode="before")
    @classmethod
    def legacy_delta(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            # Older scripted adapters used an empty list as explicit clearing.
            value.setdefault(
                "constraints_action",
                "replace" if value.get("constraints") == [] else "add",
            )
            value.setdefault("requested_predicates", None)
            value.setdefault("requested_information", None)
        return value

    @model_validator(mode="after")
    def valid_changes(self):
        if self.constraints is None and self.constraints_action != "add":
            raise ValueError("Requirement operation needs explicit values")
        if self.constraints is not None and len(set(self.constraints)) != len(
            self.constraints
        ):
            raise ValueError("Unique requirements required")
        if self.requested_predicates is not None and (
            not self.requested_predicates
            or len(set(self.requested_predicates)) != len(self.requested_predicates)
            or not set(self.requested_predicates).issubset(
                {
                    "size_cm",
                    "coating",
                    "warranty_months",
                    "price",
                    "returns_days",
                    "delivery_available",
                    "care",
                    "cooking",
                    "induction_compatible",
                    "dishwasher_safe",
                }
            )
        ):
            raise ValueError("Bounded unique supported predicates required")
        return self


class ConversationUnderstanding(Understanding):
    explicit_language: Literal["en", "si", "ta", "si-Latn", "si-en", "ta-en"] | None
    discovery: DiscoveryDelta


Condition = Literal[
    "manufacturing_defects_only",
    "proof_of_purchase_required",
    "wear_excluded",
    "accidental_damage_excluded",
    "unused_and_packaged",
    "staff_assessment_required",
]


class ApprovedFact(StrictModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    predicate: Predicate
    subject: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=80)
    unit: Literal["cm", "months", "days", "LKR", "boolean", "text"]
    conditions: list[Condition] = Field(max_length=6)
    chunk_position: int = Field(ge=0, le=99)
    quote: str = Field(min_length=1, max_length=2000)


class FactualClaim(StrictModel):
    document_id: str = Field(min_length=1, max_length=36)
    chunk_id: str = Field(min_length=1, max_length=36)
    fact: ApprovedFact


class ConversationDraft(Draft):
    claims: list[FactualClaim] = Field(max_length=3)
