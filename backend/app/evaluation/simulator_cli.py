"""Interactive fictional chat and separate scripted contract evaluation."""

import argparse
import json
import os
import sys

from app.core.config import get_settings
from app.evaluation.config import EvaluationSettings, require_offline
from app.evaluation.simulator import DISCLOSURE, Simulator
from app.evaluation.simulator_limits import LimitReached, Limits
from app.evaluation.simulator_provider import LANGUAGES
from app.evaluation.simulator_reporting import export, report
from app.integrations.conversation import ConversationUnderstanding

HELP = """/start | /reset | /end | /help | /history | /inspect | /report | /export | /exit
/language en|si|ta|si-Latn|si-en|ta-en : explicit preference on the next turn
/semantic {ConversationUnderstanding JSON} : validated interpretation for next turn
/fail timeout|rate_limit : inject one offline analysis failure on the next turn
Type fictional customer text after /start. Reports omit messages/drafts/quotes.
Manual semantics are limited rules; unknown phrasing clarifies. Use /semantic
for explicit operator interpretation. Scripted evaluation is a separate launch.
Unsent drafts are displayed locally and never added as delivered context."""


def terminal(simulator, output_dir, *, read=input, write=print):
    write(DISCLOSURE)
    write(HELP)
    language, explicit, analysis, failure = "en", None, None, None
    try:
        while True:
            try:
                line = read("fictional> ").strip()
                if not line:
                    continue
                command, _, argument = line.partition(" ")
                if command == "/exit":
                    break
                if command == "/help":
                    write(HELP)
                elif command == "/start":
                    write(json.dumps(simulator.start()))
                    language, explicit, analysis, failure = "en", None, None, None
                elif command == "/reset":
                    write(json.dumps(simulator.reset()))
                    language, explicit, analysis, failure = "en", None, None, None
                elif command == "/end":
                    simulator.end()
                elif command == "/language":
                    if argument not in LANGUAGES:
                        raise ValueError("Unsupported language code")
                    language = explicit = argument
                elif command == "/semantic":
                    analysis = ConversationUnderstanding.model_validate_json(argument)
                    write("Validated operator interpretation queued for next message.")
                elif command == "/fail":
                    if argument not in {"timeout", "rate_limit"}:
                        raise ValueError(
                            "Only timeout or rate_limit mock failure supported"
                        )
                    failure = argument
                elif command == "/history":
                    write(
                        json.dumps(
                            [
                                {
                                    "turn": r["turn"],
                                    "message": r["message"],
                                    "draft": r["draft"],
                                    "delivery": "unsent",
                                }
                                for r in simulator.rows
                                if simulator.active
                                and r["conversation_id"] == simulator.active["id"]
                            ],
                            ensure_ascii=False,
                        )
                    )
                elif command == "/inspect":
                    write(json.dumps(simulator.inspect(), ensure_ascii=False))
                elif command == "/report":
                    payload = report(simulator)
                    write(
                        json.dumps(
                            {k: v for k, v in payload.items() if k != "turns"},
                            ensure_ascii=False,
                        )
                    )
                elif command == "/export":
                    write(str(tuple(str(p) for p in export(simulator, output_dir))))
                elif command.startswith("/"):
                    write("Unknown command. Use /help.")
                else:
                    row = simulator.turn(
                        line,
                        analysis=analysis,
                        language=language,
                        explicit_language=explicit,
                        failure=failure,
                    )
                    write(json.dumps(row, ensure_ascii=False, indent=2))
                    explicit, analysis, failure = None, None, None
                    if simulator.meter.stopped:
                        write(
                            "Evaluation limit reached; session stopped. Inspect/export with a new launch if needed; this run is exported on exit."
                        )
                        break
            except (ValueError, json.JSONDecodeError):
                write(
                    "Invalid input or conversation state. Use /help; no assertion or protection was bypassed."
                )
            except LimitReached:
                write(
                    "Evaluation limit reached; stopping without further provider calls."
                )
                break
    except (EOFError, KeyboardInterrupt):
        write("Terminal input ended.")
    finally:
        simulator.end(interrupted=True)
    return export(simulator, output_dir)


def main():
    # Windows redirected streams otherwise inherit a locale codec that may not
    # represent Sinhala/Tamil. This changes only this simulator process's IO.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("manual", "scripted"))
    parser.add_argument("--fictional-only", action="store_true", required=True)
    parser.add_argument("--output-dir", default="test-results/m45b")
    for name, field in Limits.model_fields.items():
        parser.add_argument(
            "--" + name.replace("_", "-"),
            type=float if name in {"seconds", "turn_seconds"} else int,
            default=field.default,
        )
    args = parser.parse_args()
    require_offline()
    # Process-only switches for this offline CLI; external capability guards above
    # run first and are never changed or overridden here.
    os.environ["AI_CONVERSATION_ENABLED"] = "true"
    os.environ["AI_KNOWLEDGE_MARKET"] = "LK"
    get_settings.cache_clear()
    simulator = Simulator(
        EvaluationSettings(),
        Limits(**{k: getattr(args, k) for k in Limits.model_fields}),
    )
    try:
        if args.mode == "manual":
            paths = terminal(simulator, args.output_dir)
        else:
            print(DISCLOSURE)
            try:
                simulator.scripted()
            except LimitReached:
                pass
            paths = export(simulator, args.output_dir)
            print(json.dumps(report(simulator)["summary"], indent=2))
        print("Sanitized reports:", *(str(p) for p in paths))
    finally:
        simulator.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- don't expose credentials or database exceptions
        raise SystemExit(
            "Offline simulator failed; inspect isolated setup privately. No live calls are supported."
        ) from None
