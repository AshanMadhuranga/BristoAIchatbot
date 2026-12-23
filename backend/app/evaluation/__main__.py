"""Offline data administration only; no chat simulator or live evaluation."""

import argparse
import json

from app.evaluation.config import EvaluationSettings
from app.evaluation.dataset import cleanup_dataset, import_dataset, inspect_dataset
from app.evaluation.environment import setup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("setup", "import", "inspect", "cleanup"))
    parser.add_argument("--approve-fictional", action="store_true")
    parser.add_argument("--confirm-dataset")
    args = parser.parse_args()
    settings = EvaluationSettings()
    if args.operation == "setup":
        result = setup(settings)
    elif args.operation == "import":
        result = import_dataset(settings, approve=args.approve_fictional)
    elif args.operation == "cleanup":
        result = cleanup_dataset(settings, args.confirm_dataset)
    else:
        result = inspect_dataset(settings)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- administrative CLI must not expose credentials/SQL
        raise SystemExit(
            "Offline evaluation operation failed; verify isolated configuration and dataset status privately."
        ) from None
