"""4.5D disposable mock-only focused/full wrapper. Never activates live CLI."""

import os
import sys
from uuid import uuid4

from run_m45c import main

if __name__ == "__main__":
    os.environ["BRISTO_M45D_DISPOSABLE"] = "generated-by-m45d-runner"
    os.environ["BRISTO_M45D_NONCE"] = uuid4().hex
    if len(sys.argv) == 1:
        sys.argv.extend(
            [
                "tests/test_live_activation.py",
                "tests/test_real_evaluation.py",
                "tests/test_request_continuity.py",
            ]
        )
    try:
        raise SystemExit(main())
    except Exception:  # noqa: BLE001 -- generated DSNs must never be printed
        raise SystemExit(
            "Guarded 4.5D setup failed; no live execution attempted."
        ) from None
