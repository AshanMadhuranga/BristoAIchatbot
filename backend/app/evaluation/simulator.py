"""Draft-only conversations through existing runtime orchestration in the eval DB."""

import time
from copy import deepcopy
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.evaluation.benchmarks import journeys, understanding
from app.evaluation.config import check_connection, require_offline
from app.evaluation.dataset import check_marker
from app.evaluation.environment import engines
from app.evaluation.knowledge import identifier, mock_embedder
from app.evaluation.simulator_limits import (
    LimitReached,
    Meter,
    MeteredEmbedding,
    MeteredProvider,
)
from app.evaluation.simulator_provider import FactProvider, interpret
from app.integrations.ai import AIProviderError
from app.models.domain import (
    Conversation,
    Customer,
    CustomerChannelIdentity,
    Message,
    Product,
    ProductVariant,
)
from app.services.ai_orchestration import process_message
from app.services.conversation_discovery import resolve_request
from app.services.fact_grounding import render_fact, validate_fact
from app.services.knowledge_retrieval import ProductAwareRetriever

DISCLOSURE = "OFFLINE MOCK ONLY: rules/scripted semantics and deterministic embeddings; not real AI or language accuracy. Fictional input only. All drafts require human review and are UNSENT."


class Simulator:
    def __init__(self, settings, limits=None):
        require_offline()
        if (
            not get_settings().ai_conversation_enabled
            or get_settings().ai_knowledge_market != "LK"
        ):
            raise ValueError(
                "Simulator requires conversation mode and LK evaluation market"
            )
        self.owner, self.runtime = engines(settings)
        try:
            with Session(self.runtime) as session:
                check_connection(session)
                if check_marker(session).status != "approved":
                    raise ValueError(
                        "Import and explicitly approve the fictional dataset first"
                    )
        except Exception:
            self.close()
            raise
        self.meter = Meter(limits)
        self.conversations = []
        self.active = None
        self.rows = []
        self.planned_journeys = []

    def close(self):
        self.owner.dispose()
        self.runtime.dispose()

    def start(self, *, journey=None, expected_turns=None):
        require_offline()
        self.meter.turn_started = self.meter.clock()
        self.meter.check()
        if self.active is not None:
            raise ValueError("End or reset the current conversation first")
        with Session(self.runtime) as session, session.begin():
            check_connection(session)
            if check_marker(session).status != "approved":
                raise ValueError("Evaluation dataset is no longer approved")
            customer = Customer(
                display_name="FICTIONAL M45B simulator customer", is_test_data=True
            )
            session.add(customer)
            session.flush()
            identity = CustomerChannelIdentity(
                customer_id=customer.id,
                channel="website",
                account_id="m45b-fictional",
                external_id=str(customer.id),
                is_test_data=True,
            )
            session.add(identity)
            session.flush()
            conversation = Conversation(identity_id=identity.id, is_test_data=True)
            session.add(conversation)
            session.flush()
            self.active = {
                "id": str(conversation.id),
                "journey": journey,
                "expected_turns": expected_turns,
                "turns": 0,
                "status": "open",
                "mode": "scripted" if journey else "manual",
            }
        self.conversations.append(self.active)
        return deepcopy(self.active)

    def end(self, *, interrupted=False):
        if self.active is None:
            return
        with Session(self.runtime) as session, session.begin():
            check_connection(session)
            conversation = session.get(
                Conversation, UUID(self.active["id"]), with_for_update=True
            )
            conversation.status = "closed"
        expected = self.active["expected_turns"]
        complete = self.active["turns"] > 0 and (
            expected is None or self.active["turns"] == expected
        )
        failed = any(
            r["error_code"] or r["status"] != "completed"
            for r in self.rows
            if r["conversation_id"] == self.active["id"]
        )
        self.active["status"] = (
            "complete" if complete and not interrupted and not failed else "incomplete"
        )
        for planned in self.planned_journeys:
            if planned.get("conversation_id") == self.active["id"]:
                planned["status"] = self.active["status"]
                planned["turns"] = self.active["turns"]
        self.active = None

    def reset(self):
        self.end(interrupted=True)
        return self.start()

    def inspect(self):
        if self.active is None:
            return {"conversation": None}
        with Session(self.runtime) as session:
            conversation = session.get(Conversation, UUID(self.active["id"]))
            return {
                "conversation": deepcopy(self.active),
                "state": deepcopy(conversation.discovery_state),
                "discovery_version": conversation.discovery_version,
            }

    def turn(
        self,
        message,
        *,
        analysis=None,
        expected=None,
        language="en",
        explicit_language=None,
        failure=None,
    ):
        require_offline()
        if self.active is None:
            raise ValueError("Start a fictional conversation first")
        if (
            not get_settings().ai_conversation_enabled
            or get_settings().ai_knowledge_market != "LK"
        ):
            raise ValueError(
                "Conversation mode and LK evaluation market must remain enabled"
            )
        if (
            not isinstance(message, str)
            or not message.strip()
            or len(message) > 1000
            or any(ord(c) < 32 and c not in "\n\t" for c in message)
        ):
            raise ValueError(
                "Use 1-1000 characters of fictional customer text without terminal controls"
            )
        self.meter.turn_started = self.meter.clock()
        self.meter.check()
        analysis = analysis or interpret(message, language, explicit_language)
        started = time.monotonic()
        before = self.meter.snapshot()
        with Session(self.runtime) as session, session.begin():
            check_connection(session)
            if check_marker(session).status != "approved":
                raise ValueError("Evaluation dataset is no longer approved")
            conversation = session.get(
                Conversation, UUID(self.active["id"]), with_for_update=True
            )
            if not conversation.is_test_data or conversation.status != "open":
                raise ValueError("Open fictional simulator conversation required")
            previous_version = conversation.discovery_version
            previous_state = deepcopy(conversation.discovery_state or {})
            conversation.inbound_count += 1
            source = Message(
                conversation_id=conversation.id,
                direction="inbound",
                body=message,
                is_test_data=True,
                acceptance_sequence=conversation.inbound_count,
            )
            session.add(source)
            session.flush()
            source_id = source.id
        information, _ = resolve_request(analysis.discovery, previous_state)
        kind = {
            "price": "product",
            "specifications": "product",
            "comparison": "product",
        }.get(information, information)
        if kind not in {
            "product",
            "warranty",
            "care",
            "instructions",
            "delivery",
            "returns",
            "cooking",
        }:
            kind = "product"
        failure_code = {"rate_limit": "rate_limited"}.get(failure, failure)
        provider = FactProvider(
            analysis, error=AIProviderError(failure_code) if failure_code else None
        )
        retriever = ProductAwareRetriever(
            self.runtime,
            MeteredEmbedding(mock_embedder([message], kind=kind), self.meter),
            market="LK",
        )
        metered_provider = MeteredProvider(provider, self.meter)
        try:
            result = process_message(
                self.runtime,
                source_id,
                metered_provider,
                retriever,
            )
        except Exception:  # noqa: BLE001 -- never export SQL, credential-bearing exceptions or input
            result = {
                "status": "failed",
                "result": None,
                "error_code": "evaluation_processing_failed",
                "eligible_for_review": False,
            }
        with Session(self.runtime) as session:
            committed = session.get(Conversation, UUID(self.active["id"]))
            state = deepcopy(committed.discovery_state or {})
            version = committed.discovery_version
            variant = (
                session.get(ProductVariant, UUID(state["selected_variant_id"]))
                if state.get("selected_variant_id")
                else None
            )
            product = session.get(Product, variant.product_id) if variant else None
            sku = variant.sku if variant else None
        draft = result.get("result") or {}
        checks = compare(expected, draft, state, sku) if expected is not None else {}
        updated = (
            not result.get("error_code")
            and result["status"] == "completed"
            and analysis.confidence >= 0.7
            and analysis.language != "unknown"
        )
        state_continuity = (
            (
                version == previous_version + 1
                and state.get("state_version") == version
                and state.get("source_message_id") == str(source_id)
            )
            if updated
            else (version == previous_version and state == previous_state)
        )
        if expected is not None:
            checks["state_continuity"] = state_continuity
            checks["review_eligibility"] = result.get("eligible_for_review") is True
        row = {
            "conversation_id": self.active["id"],
            "journey": self.active["journey"],
            "mode": self.active["mode"],
            "turn": self.active["turns"] + 1,
            "message": message,
            "draft": draft.get("response"),
            "analysis_completed": metered_provider.analyzed,
            "detected_language": analysis.language
            if metered_provider.analyzed
            else None,
            "requested_language": analysis.explicit_language,
            "response_language": draft.get("language"),
            "intent": analysis.intent if metered_provider.analyzed else None,
            "product": product.name if product else None,
            "sku": sku,
            "variant_id": state.get("selected_variant_id"),
            "state": state,
            "state_continuity": state_continuity,
            "evidence": draft.get("citations", []),
            "outcome": draft.get("outcome"),
            "clarification": state.get("pending_clarification"),
            "handoff": draft.get("outcome") == "human_handoff",
            "requires_review": draft.get("requires_review"),
            "eligible_for_review": result.get("eligible_for_review", False),
            "delivery": "unsent",
            "status": result["status"],
            "error_code": result.get("error_code"),
            "duration_seconds": round(time.monotonic() - started, 6),
            "provider_calls": {
                k: self.meter.calls[k] - before["calls"][k] for k in self.meter.calls
            },
            "accounting": self.meter.snapshot(),
            "expected": deepcopy(expected),
            "checks": checks,
        }
        self.active["turns"] += 1
        self.rows.append(row)
        return deepcopy(row)

    def scripted(self):
        if self.active is not None:
            raise ValueError("End the manual conversation before scripted evaluation")
        if self.planned_journeys:
            raise ValueError(
                "Scripted evaluation is already registered; use a fresh launch"
            )
        script = journeys()
        self.planned_journeys = [
            {
                "id": j["id"],
                "expected_turns": len(j["turns"]),
                "turns": 0,
                "status": "unstarted",
                "conversation_id": None,
            }
            for j in script
        ]
        try:
            for journey, planned in zip(script, self.planned_journeys, strict=True):
                self.start(journey=journey["id"], expected_turns=len(journey["turns"]))
                planned.update(status="open", conversation_id=self.active["id"])
                try:
                    language = journey["language"]
                    for turn in journey["turns"]:
                        if self.meter.stopped:
                            break
                        language = turn["expected"].get("language", language)
                        self.turn(
                            turn["message"],
                            analysis=understanding(turn, journey["language"]),
                            expected={**turn["expected"], "language": language},
                        )
                finally:
                    self.end(interrupted=self.meter.stopped)
                if self.meter.stopped:
                    break
        except LimitReached:
            # Admission can stop before the first conversation or between
            # journeys. The registered plan still accounts for every omission.
            pass
        return self.rows


def compare(expected, result, state, sku):
    checks = {
        "outcome": result.get("outcome") == expected["outcome"],
        "mandatory_review": result.get("requires_review") is True,
    }
    if "sku" in expected:
        checks["product_selection"] = sku == expected["sku"]
    if "language" in expected:
        checks["language"] = result.get("language") == expected["language"]
    if "comparison" in expected:
        checks["comparison"] = set(state.get("comparison_variants", [])) == {
            str(identifier(s)) for s in expected["comparison"]
        }
    if "requirements" in expected:
        checks["requirements"] = (
            state.get("preferences", {}).get("constraints", {}).get("value", [])
            == expected["requirements"]
        )
    facts = expected.get("canonical_facts", [])
    if facts:
        ids = {c["fact_id"] for c in result.get("citations", []) if "fact_id" in c}
        checks["evidence_coverage"] = all(f["id"] in ids for f in facts)
        checks["factual_completeness"] = all(
            render_fact(validate_fact(f), result["language"])
            in result.get("response", "")
            for f in facts
        )
    if (
        expected["outcome"] == "human_handoff"
        or result.get("outcome") == "human_handoff"
    ):
        checks["handoff"] = expected["outcome"] == result.get("outcome")
    return checks
