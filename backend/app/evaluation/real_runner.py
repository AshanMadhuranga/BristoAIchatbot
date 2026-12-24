"""Foreground raw-message evaluation through the unchanged business engine."""

import re
import time
from copy import deepcopy
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.evaluation.benchmarks import journeys
from app.evaluation.real_config import EvaluationScope, offline_settings
from app.evaluation.real_dataset import marker
from app.evaluation.real_environment import engine_for
from app.evaluation.real_ledger import EvaluationStopped
from app.evaluation.real_provider import ProfileEmbedding, RecordingProvider
from app.evaluation.simulator import compare
from app.models.domain import (
    Conversation,
    Customer,
    CustomerChannelIdentity,
    KnowledgeChunk,
    Message,
    ProductVariant,
)
from app.services.ai_orchestration import process_message
from app.services.knowledge_retrieval import ProductAwareRetriever, content_hash


class RealRunner:
    def __init__(self, environment, session):
        if environment.admin_database_url is not None:
            raise ValueError("Chat process must not hold an owner database credential")
        self.settings = offline_settings()
        self.session, self.environment = session, environment
        self.runtime = engine_for(environment)
        self.embedder = ProfileEmbedding(session)
        self.rows, self.planned, self.conversations = [], [], []
        self.active = None
        self.scope = EvaluationScope(environment, self.runtime, self.settings)
        try:
            with Session(self.runtime) as db:
                marker(db, ready=True)
                chunks = db.scalars(
                    select(KnowledgeChunk).where(KnowledgeChunk.embedding.is_not(None))
                ).all()
                if not chunks or any(
                    c.embedding_model != self.embedder.model
                    or c.embedding_hash != content_hash(c.content)
                    for c in chunks
                ):
                    raise ValueError("Dataset embedding profile/content does not match")
        except Exception:
            self.runtime.dispose()
            raise

    def close(self):
        self.runtime.dispose()

    def start(self, *, journey=None, expected_turns=None):
        self.session.ledger.begin_turn()
        if self.active is not None:
            raise ValueError("End or reset first")
        with Session(self.runtime) as db, db.begin():
            marker(db, ready=True)
            customer = Customer(
                display_name="FICTIONAL M45C offline evaluation", is_test_data=True
            )
            db.add(customer)
            db.flush()
            identity = CustomerChannelIdentity(
                customer_id=customer.id,
                channel="website",
                account_id="m45c-fictional",
                external_id=str(customer.id),
                is_test_data=True,
            )
            db.add(identity)
            db.flush()
            conversation = Conversation(identity_id=identity.id, is_test_data=True)
            db.add(conversation)
            db.flush()
            self.active = {
                "id": str(conversation.id),
                "journey": journey,
                "expected_turns": expected_turns,
                "turns": 0,
                "status": "open",
            }
        self.conversations.append(self.active)
        return deepcopy(self.active)

    def end(self, *, interrupted=False):
        if self.active is None:
            return
        with Session(self.runtime) as db, db.begin():
            conversation = db.get(
                Conversation, UUID(self.active["id"]), with_for_update=True
            )
            conversation.status = "closed"
        failed = any(
            r["error_code"]
            for r in self.rows
            if r["conversation_id"] == self.active["id"]
        )
        complete = self.active["turns"] > 0 and self.active["expected_turns"] in {
            None,
            self.active["turns"],
        }
        self.active["status"] = (
            "complete" if complete and not interrupted and not failed else "incomplete"
        )
        for plan in self.planned:
            if plan.get("conversation_id") == self.active["id"]:
                plan.update(status=self.active["status"], turns=self.active["turns"])
        self.active = None

    def reset(self):
        self.end(interrupted=True)
        return self.start()

    def inspect(self):
        if self.active is None:
            return {"state": None}
        with Session(self.runtime) as db:
            row = db.get(Conversation, UUID(self.active["id"]))
            return {
                "state": deepcopy(row.discovery_state or {}),
                "version": row.discovery_version,
            }

    def turn(self, message, *, expected=None):
        offline_settings()
        if self.active is None:
            raise ValueError("Start a fictional conversation first")
        if (
            not isinstance(message, str)
            or not message.strip()
            or len(message) > 1000
            or any(ord(c) < 32 and c not in "\n\t" for c in message)
        ):
            raise ValueError(
                "1–1000 fictional characters without terminal controls required"
            )
        if re.search(
            r"sk-[A-Za-z0-9_-]{12,}|postgres(?:ql)?(?:\+psycopg)?://|bearer\s+\S+",
            message,
            re.IGNORECASE,
        ):
            raise ValueError(
                "Credentials or connection strings are not fictional messages"
            )
        self.session.ledger.begin_turn()
        previous = self.inspect()
        with Session(self.runtime) as db, db.begin():
            marker(db, ready=True)
            conversation = db.get(
                Conversation, UUID(self.active["id"]), with_for_update=True
            )
            if conversation.status != "open" or not conversation.is_test_data:
                raise ValueError("Open fictional conversation required")
            conversation.inbound_count += 1
            source = Message(
                conversation_id=conversation.id,
                direction="inbound",
                body=message,
                acceptance_sequence=conversation.inbound_count,
                is_test_data=True,
            )
            db.add(source)
            db.flush()
            source_id = source.id
        provider = RecordingProvider(self.session)
        retriever = ProductAwareRetriever(self.runtime, self.embedder, market="LK")
        retrieved = []

        def observe(sources):
            retrieved.extend(
                {
                    "document_id": s.document_id,
                    "chunk_id": s.chunk_id,
                    "score": s.score,
                    "fact_ids": [f["id"] for f in s.facts],
                }
                for s in sources
            )

        retriever.observer = observe
        embedding_before = self.embedder.seconds
        started = time.monotonic()
        result = process_message(
            self.runtime, source_id, provider, retriever, evaluation_scope=self.scope
        )
        current = self.inspect()
        state = current["state"]
        with Session(self.runtime) as db:
            variant = (
                db.get(ProductVariant, UUID(state["selected_variant_id"]))
                if state.get("selected_variant_id")
                else None
            )
            sku = variant.sku if variant else None
        draft = result.get("result") or {}
        analysis = provider.analysis or {}
        accepted_ids = (
            {c.get("fact_id") for c in draft.get("citations", [])}
            if draft.get("claims_validated")
            else set()
        )
        accepted = [
            c
            for c in (provider.proposed or {}).get("claims", [])
            if c["fact"]["id"] in accepted_ids
        ]
        committed = current["version"] == previous["version"] + 1 and state.get(
            "source_message_id"
        ) == str(source_id)
        unchanged = current == previous
        checks = compare(expected, draft, state, sku) if expected else {}
        checks["state_transaction_consistency"] = committed or unchanged
        previous_preferences = previous["state"].get("preferences", {})
        checks["unchanged_preference_provenance"] = all(
            preference == previous_preferences[key]
            for key, preference in state.get("preferences", {}).items()
            if key in {"requested_information", "language"}
            and key in previous_preferences
            and preference.get("value") == previous_preferences[key].get("value")
        )
        checks["mandatory_review"] = draft.get("requires_review") is True
        row = {
            "conversation_id": self.active["id"],
            "journey": self.active["journey"],
            "turn": self.active["turns"] + 1,
            "message": message,
            "draft": draft.get("response"),
            "sku": sku,
            "analysis": analysis,
            "proposed": provider.proposed,
            "accepted_claims": accepted,
            "retrieval": retrieved,
            "evidence": draft.get("citations", []),
            "state": state,
            "outcome": draft.get("outcome"),
            "response_language": draft.get("language"),
            "requires_review": draft.get("requires_review"),
            "eligible_for_review": result.get("eligible_for_review", False),
            "delivery": "unsent",
            "status": result["status"],
            "error_code": result.get("error_code"),
            "duration_seconds": time.monotonic() - started,
            "phase_seconds": {
                **provider.timings,
                "query_embedding": self.embedder.seconds - embedding_before,
            },
            "expected": deepcopy(expected),
            "checks": checks,
        }
        self.rows.append(row)
        self.active["turns"] += 1
        return deepcopy(row)

    def scripted(self, script=None):
        if self.active or self.planned:
            raise ValueError("Use a fresh scripted run")
        script = journeys() if script is None else script
        self.planned = [
            {
                "id": j["id"],
                "expected_turns": len(j["turns"]),
                "turns": 0,
                "status": "unstarted",
            }
            for j in script
        ]
        try:
            for journey, planned in zip(script, self.planned, strict=True):
                self.start(journey=journey["id"], expected_turns=len(journey["turns"]))
                planned.update(status="open", conversation_id=self.active["id"])
                try:
                    response_language = journey["language"]
                    for turn in journey["turns"]:
                        response_language = turn["expected"].get(
                            "language", response_language
                        )
                        # No semantic delta or gold language enters the provider.
                        self.turn(
                            turn["message"],
                            expected={
                                **turn["expected"],
                                "language": response_language,
                                "analysis_labels": {
                                    "language": journey["language"],
                                    "intent": turn.get("intent", "product_information"),
                                    "requested_information": turn["delta"].get(
                                        "requested_information", "general"
                                    ),
                                },
                            },
                        )
                        self.session.ledger.check()
                finally:
                    self.end(
                        interrupted=self.session.ledger.snapshot()["stop_reason"]
                        is not None
                    )
        except EvaluationStopped:
            pass
        return self.rows
