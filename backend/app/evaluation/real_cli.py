"""4.5C OFFLINE ONLY. No API key, live transport or paid-execution switch."""

import argparse
import json
import os
from pathlib import Path

import httpx

from app.evaluation.real_config import RealEnvironment, offline_settings
from app.evaluation.real_dataset import index_prepared, inspect, prepare, retire
from app.evaluation.real_environment import setup
from app.evaluation.real_ledger import EvaluationStopped, Ledger, Manifest
from app.evaluation.real_provider import MockSession, ProfileEmbedding
from app.evaluation.real_reporting import export, report
from app.evaluation.real_runner import RealRunner

DISCLOSURE = "FICTIONAL OFFLINE MOCK HTTP ONLY. Model choice unapproved; no real AI accuracy or paid requests. Structured model claims are server-rendered. All drafts require review and remain UNSENT."


def replay_transport(path):
    fixture = json.loads(Path(path).read_text(encoding="utf-8"))
    if fixture.get("mode") != "offline-mock-http":
        raise ValueError("Explicit offline replay fixture required")

    def handler(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/embeddings":
            vector = fixture.get("embeddings", {}).get(
                body["input"], fixture.get("default_embedding")
            )
            if (
                vector is None
                and type(fixture.get("embedding_axis")) is int
                and 0 <= fixture["embedding_axis"] < 1536
            ):
                vector = [0.0] * 1536
                vector[fixture["embedding_axis"]] = 1.0
            return httpx.Response(
                200,
                json={"data": [{"embedding": vector}], "usage": {"prompt_tokens": 1}},
            )
        data = json.loads(body["input"][0]["content"])
        phase = "composition" if "sources" in data else "analysis"
        message = data["messages"][-1]["text"]
        if (
            phase == "composition"
            and fixture.get("composition_mode") == "copy-approved-facts"
        ):
            from app.evaluation.simulator_provider import FactProvider
            from app.integrations.ai import Source

            value = (
                FactProvider()
                .compose(
                    [],
                    data["response_language"],
                    [Source(**s) for s in data["sources"]],
                    discovery=data["discovery_state"],
                )
                .value.model_dump()
            )
        else:
            value = fixture[phase][message]
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(value)}],
                    }
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    return httpx.MockTransport(handler)


def write_example(directory):
    from app.evaluation.benchmarks import understanding

    entries = {
        "Nonstick frying pan price": {
            "product_labels": ["Nonstick frying pan"],
            "requested_information": "price",
        },
        "24cm": {"action": "refine", "size_cm": 24, "requested_information": None},
        "28cm": {"action": "refine", "size_cm": 28, "requested_information": None},
        "warranty": {"action": "follow_up", "requested_information": "warranty"},
        "Please answer in English": {
            "action": "follow_up",
            "requested_information": None,
        },
    }
    fixture = {
        "mode": "offline-mock-http",
        "embedding_axis": 0,
        "composition_mode": "copy-approved-facts",
        "analysis": {
            message: understanding(
                {
                    "delta": delta,
                    "explicit_language": "en"
                    if message == "Please answer in English"
                    else None,
                },
                "en",
            ).model_dump()
            for message, delta in entries.items()
        },
    }
    path = Path(directory) / "example-replay.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fixture, indent=2), encoding="utf-8")
    return path


def terminal(runner, directory, *, read=input, write=print):
    write(DISCLOSURE if runner.session.offline_only else "PAID FICTIONAL EVALUATION: actual requests consume the approved ledger. Model claims are server-rendered, UNSENT and require human review. Fictional input only; no delivery or scheduling.")
    write(
        "/start /reset /end /history /inspect /report /export /help /exit; type fictional customer text. No /semantic override."
    )
    try:
        while True:
            try:
                value = read("fictional-mock-http> ").strip()
                if value == "/exit":
                    break
                if value in {"/start", "/reset"}:
                    write(
                        json.dumps(
                            runner.start() if value == "/start" else runner.reset()
                        )
                    )
                elif value == "/end":
                    runner.end()
                elif value == "/inspect":
                    write(json.dumps(runner.inspect(), ensure_ascii=False))
                elif value == "/history":
                    write(
                        json.dumps(
                            [
                                {
                                    "input": r["message"],
                                    "draft": r["draft"],
                                    "delivery": "unsent",
                                }
                                for r in runner.rows
                                if runner.active
                                and r["conversation_id"] == runner.active["id"]
                            ],
                            ensure_ascii=False,
                        )
                    )
                elif value == "/report":
                    write(json.dumps(report(runner)["summary"]))
                elif value == "/export":
                    write(str(export(runner, directory)))
                elif value.startswith("/"):
                    write(
                        "Use /start /reset /end /history /inspect /report /export /exit. Language changes must be typed as customer messages."
                    )
                elif value:
                    write(json.dumps(runner.turn(value), ensure_ascii=False, indent=2))
            except ValueError:
                write("Invalid fictional input or state; no operation bypassed.")
            except EvaluationStopped:
                write("Evaluation stopped at its limit; no further request.")
                break
    except (EOFError, KeyboardInterrupt):
        write("Input ended.")
    finally:
        runner.end(interrupted=True)
        export(runner, directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "operation",
        choices=[
            "setup",
            "prepare",
            "inspect",
            "retire",
            "schema-check",
            "index-mock",
            "manual-mock",
            "scripted-mock",
            "capacity",
            "example-replay",
        ],
    )
    parser.add_argument("--manifest")
    parser.add_argument("--ledger")
    parser.add_argument("--replay")
    parser.add_argument("--approve-fictional", action="store_true")
    parser.add_argument("--fictional-only", action="store_true")
    parser.add_argument("--confirm-dataset")
    parser.add_argument("--output-dir", default="test-results/m45c-offline")
    args = parser.parse_args()
    offline_settings()
    manifest = (
        Manifest.model_validate_json(Path(args.manifest).read_text(encoding="utf-8"))
        if args.manifest
        else Manifest()
    )
    if args.operation == "capacity":
        print(json.dumps(manifest.capacity(), indent=2))
        return
    if args.operation == "example-replay":
        print(write_example(args.output_dir))
        return
    environment = RealEnvironment()
    if args.operation in {"setup", "schema-check"}:
        print(
            json.dumps(setup(environment, check_only=args.operation == "schema-check"))
        )
    elif args.operation == "prepare":
        print(json.dumps(prepare(environment, approve=args.approve_fictional)))
    elif args.operation == "inspect":
        print(json.dumps(inspect(environment)))
    elif args.operation == "retire":
        retire(environment, args.confirm_dataset)
    else:
        if not args.fictional_only or not args.ledger or not args.replay:
            parser.error(
                "--fictional-only, --ledger and --replay are required for mock execution"
            )
        ledger = Ledger(args.ledger, manifest)
        runner = None
        try:
            session = MockSession(ledger, replay_transport(args.replay))
            if args.operation == "index-mock":
                print(
                    json.dumps(index_prepared(environment, ProfileEmbedding(session)))
                )
            else:
                if os.environ.get(
                    "BRISTO_REAL_EVAL_ADMIN_DATABASE_URL"
                ) or os.environ.get("BRISTO_REAL_EVAL_POSTGRES_PASSWORD"):
                    raise ValueError(
                        "Remove owner credentials from the chat process environment"
                    )
                runner = RealRunner(environment, session)
                print(DISCLOSURE)
                if args.operation == "manual-mock":
                    terminal(runner, args.output_dir)
                else:
                    try:
                        runner.scripted()
                    finally:
                        export(runner, args.output_dir)
                print(json.dumps(report(runner)["summary"]))
        finally:
            if runner:
                runner.close()
            ledger.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- no SQL, credentials or raw provider errors
        raise SystemExit(
            "Offline 4.5C operation failed; inspect sanitized report and configuration."
        ) from None
