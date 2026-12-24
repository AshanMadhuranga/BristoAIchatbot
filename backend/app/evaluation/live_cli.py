"""Explicit paid commands; defaults generate UNAPPROVED proposals without traffic."""

import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import SecretStr

from app.evaluation.benchmarks import journeys
from app.evaluation.knowledge import bundle_digest
from app.evaluation.live_controls import Authorization, LiveLedger, LiveManifest
from app.evaluation.live_transport import LiveSession
from app.evaluation.real_cli import terminal
from app.evaluation.real_config import RealEnvironment, offline_settings
from app.evaluation.real_dataset import index_prepared
from app.evaluation.real_provider import ProfileEmbedding, RecordingProvider
from app.evaluation.real_reporting import export, report
from app.evaluation.real_runner import RealRunner
from app.integrations.ai import ContextMessage

STAGES = {
    "compatibility": {
        "attempts": 4,
        "tokens": 60000,
        "spending_microusd": 200000,
        "seconds": 120,
    },
    "index": {
        "attempts": 70,
        "tokens": 600000,
        "spending_microusd": 50000,
        "seconds": 600,
    },
    "smoke": {
        "attempts": 50,
        "tokens": 600000,
        "spending_microusd": 1000000,
        "seconds": 600,
    },
    "pilot": {
        "attempts": 100,
        "tokens": 1200000,
        "spending_microusd": 2000000,
        "seconds": 1200,
    },
    "benchmark": {
        "attempts": 300,
        "tokens": 3400000,
        "spending_microusd": 7000000,
        "seconds": 2700,
    },
}


def proposal(directory, scope="compatibility"):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    names = (
        ["compatibility"]
        if scope == "compatibility"
        else ["compatibility", "index", "smoke"]
        if scope == "initial"
        else list(STAGES)
    )
    stages = {name: STAGES[name] for name in names}
    manifest = LiveManifest(
        model="gpt-6.1-terra",
        embedding_model="text-embedding-3-small",
        tokenizer_model="operator-must-verify-byte-BPE-model-encoding",
        pricing_version="PROPOSED-2026-12-24-not-approved",
        input_microusd_per_million=1000000,
        input_reservation_microusd_per_million=2500000,
        cached_input_microusd_per_million=50000,
        output_microusd_per_million=5000000,
        embedding_microusd_per_million=20000,
        attempts=sum(s["attempts"] for s in stages.values()),
        tokens=sum(s["tokens"] for s in stages.values()),
        spending_microusd=(
            sum(s["spending_microusd"] for s in stages.values()) * 100 + 79
        )
        // 80,
        seconds=sum(s["seconds"] for s in stages.values()),
        turn_seconds=60,
    )
    now = datetime.now(UTC)
    authorization = Authorization(
        authorization_id="operator-must-assign-unique-id",
        approved_by="UNAPPROVED",
        project_id="proj_operator_must_select",
        manifest_digest=manifest.digest,
        dataset_digest=bundle_digest(),
        ledger_path=str(directory / "cumulative.sqlite"),
        not_before=now,
        expires_at=now + timedelta(hours=4),
        stages=stages,
    )
    (directory / "manifest.proposed.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8"
    )
    (directory / "authorization.proposed.json").write_text(
        authorization.model_dump_json(indent=2), encoding="utf-8"
    )
    return {
        "approved": False,
        "model_selected": False,
        "stages": names,
        "admission_microusd": manifest.admitted_spend,
        "envelope_microusd": manifest.spending_microusd,
        "directory": str(directory),
    }


class LiveRunner(RealRunner):
    def __init__(self, environment, session):
        if type(session) is not LiveSession or session.ledger.stage not in {
            "smoke",
            "pilot",
            "benchmark",
        }:
            raise ValueError("Chat-stage authorization required")
        session.authorize_context()
        super().__init__(environment, session)

    def turn(self, message, *, expected=None):
        row = super().turn(message, expected=expected)
        if row["error_code"] is not None or row["status"] != "completed":
            self.session.ledger.stop("provider_or_processing_failure")
        return row


def selected_journeys(stage):
    script = journeys()
    if stage == "benchmark":
        return script
    count = 2 if stage == "smoke" else 4
    selected = []
    for language in ("en", "si", "ta", "si-Latn"):
        journey = next(j for j in script if j["id"] == "discovery-" + language)
        selected.append(
            {**journey, "id": stage + "-" + language, "turns": journey["turns"][:count]}
        )
    return selected


def compatibility(session):
    # Uses the same adapters and approved fictional source facts without claiming
    # this direct contract check measures end-to-end accuracy.
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.evaluation.knowledge import identifier
    from app.evaluation.real_dataset import ACTOR
    from app.evaluation.real_environment import engine_for
    from app.integrations.ai import Source
    from app.models.domain import KnowledgeRevision
    from app.services.knowledge_retrieval import content_hash

    provider = RecordingProvider(session)
    context = [ContextMessage("user", "FICTIONAL TEST-NF-24 price")]
    engine = engine_for(session.environment)
    try:
        with Session(engine) as db:
            revision = db.scalar(
                select(KnowledgeRevision).where(
                    KnowledgeRevision.status == "approved",
                    KnowledgeRevision.approved_by == ACTOR,
                    KnowledgeRevision.kind == "product",
                    KnowledgeRevision.variant_id == identifier("TEST-NF-24"),
                )
            )
            if revision is None:
                raise ValueError(
                    "Explicitly approved fictional compatibility facts required"
                )
            from app.services.knowledge_lifecycle import intact

            if not intact(db, revision):
                raise ValueError("Fictional compatibility approval is not intact")
            from app.models.domain import KnowledgeChunk

            chunk = db.scalar(
                select(KnowledgeChunk).where(KnowledgeChunk.revision_id == revision.id)
            )
            source = Source(
                str(revision.document_id),
                str(chunk.id),
                revision.manifest["title"],
                chunk.content,
                content_hash(chunk.content),
                1,
                str(revision.id),
                revision.manifest_hash,
                tuple(revision.manifest["facts"]),
            )
        provider.analyze(context, None, discovery=None, catalogue=[])
        composed = provider.compose(
            context,
            "en",
            [source],
            discovery={
                "requested_information": "price",
                "preferences": {},
                "requested_predicates": None,
            },
        )
        from app.services.fact_grounding import grounded_conversation_answer

        grounded_conversation_answer(composed.value, "en", [source], "price")
        embedder = ProfileEmbedding(session)
        embedder.embed("FICTIONAL English embedding compatibility")
        embedder.embed("FICTIONAL தமிழ் සිංහල embedding compatibility")
        return {
            "mode": "compatibility_not_accuracy",
            "attempts": len(session.ledger.snapshot()["attempts"]),
            "paid_usage": session.ledger.snapshot(),
        }
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["proposal", "inspect-manifest", *STAGES])
    parser.add_argument(
        "--scope", choices=["compatibility", "initial", "all"], default="compatibility"
    )
    parser.add_argument("--output-dir", default="test-results/m45d-proposal")
    parser.add_argument("--manifest")
    parser.add_argument("--authorization")
    parser.add_argument("--enable-paid", action="store_true")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--manual", action="store_true")
    args = parser.parse_args()
    offline_settings()
    if args.operation == "proposal":
        print(json.dumps(proposal(args.output_dir, args.scope)))
        return
    if args.operation == "inspect-manifest":
        if not args.manifest:
            parser.error("--manifest required")
        profile = LiveManifest.model_validate_json(
            Path(args.manifest).read_text(encoding="utf-8")
        )
        print(
            json.dumps(
                {
                    "manifest_digest": profile.digest,
                    "paid_approved": profile.paid_approved,
                    "execution": profile.execution,
                    "capacity": profile.capacity(),
                },
                indent=2,
            )
        )
        return
    if (
        not args.enable_paid
        or args.confirm != "I_APPROVE_PAID_FICTIONAL_EVALUATION"
        or not args.manifest
        or not args.authorization
    ):
        parser.error(
            "Paid stages require explicit manifest, authorization, enable and exact confirmation"
        )
    manifest = LiveManifest.model_validate_json(
        Path(args.manifest).read_text(encoding="utf-8")
    )
    if manifest.execution != "live":
        raise ValueError("Paid CLI cannot activate a mock test manifest")
    authorization = Authorization.model_validate_json(
        Path(args.authorization).read_text(encoding="utf-8")
    )
    environment = RealEnvironment()
    if args.operation in {"smoke", "pilot", "benchmark"} and (
        environment.admin_database_url is not None
        or os.environ.get("BRISTO_REAL_EVAL_POSTGRES_PASSWORD")
    ):
        raise ValueError("Chat process requires runtime-only credentials")
    key_value = os.environ.get("BRISTO_PAID_EVAL_API_KEY")
    if not key_value:
        raise ValueError("Operator-injected dedicated API credential required")
    ledger = LiveLedger(
        authorization.ledger_path, manifest, authorization, args.operation, enabled=True
    )
    runner = None
    try:
        session = LiveSession(
            ledger, environment, enabled=True, key=SecretStr(key_value)
        )
        if args.operation == "compatibility":
            payload = compatibility(session)
        elif args.operation == "index":
            payload = index_prepared(environment, ProfileEmbedding(session))
        else:
            runner = LiveRunner(environment, session)
            if args.manual:
                terminal(runner, args.output_dir)
            else:
                runner.scripted(selected_journeys(args.operation))
            payload = report(runner)
        Path(args.output_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.output_dir) / "stage-result.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        ledger.db.execute(
            "UPDATE run SET stopped=coalesce(stopped,'stage_failure') WHERE id=1"
        )
        Path(args.output_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.output_dir) / "stage-result.json").write_text(
            json.dumps(
                {
                    "stage": args.operation,
                    "status": "failed",
                    "error_code": "evaluation_stage_failed",
                }
            ),
            encoding="utf-8",
        )
        raise
    finally:
        if runner:
            runner.end(interrupted=ledger.snapshot()["stop_reason"] is not None)
            export(runner, args.output_dir)
            runner.close()
        Path(args.output_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.output_dir) / "accounting.json").write_text(
            json.dumps(ledger.snapshot(), indent=2), encoding="utf-8"
        )
        ledger.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- do not expose credentials or raw errors
        raise SystemExit(
            "Controlled evaluation failed; inspect sanitized ledger/report. No automatic retry."
        ) from None
