"""Run migrations/tests only against the explicitly named local test database."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.migrations import migration_url


def preflight_directory(root):
    """Allocate a fresh run and verify pytest's filesystem operations; no ACL changes.

    Never reuse/remove existing directories: pytest clears its assigned basetemp.
    Retain each run directory for inspection.
    """
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=root))
    probe = run / "preflight"
    probe.mkdir()
    sample = probe / "probe.txt"
    sample.write_text("FICTIONAL test-directory preflight", encoding="utf-8")
    if sample.read_text(encoding="utf-8") != "FICTIONAL test-directory preflight":
        raise OSError("Temporary-directory readback failed")
    if sample not in list(probe.iterdir()):
        raise OSError("Temporary-directory listing failed")
    sample.unlink()
    probe.rmdir()
    return run / "pytest"


def main():
    settings = get_settings()
    url = make_url(migration_url())
    if (
        settings.app_env != "development"
        or url.host not in {"localhost", "127.0.0.1"}
        or url.database != "bristo_local"
    ):
        raise SystemExit(
            "Only the local Bristo development database may provision tests"
        )
    if (
        settings.ai_provider != "mock"
        or settings.ai_openai_enabled
        or settings.ai_openai_synthetic_trial
        or settings.whatsapp_outbound_enabled
        or settings.ai_scheduling_enabled
    ):
        raise SystemExit(
            "Guarded tests require mock providers and external capabilities disabled"
        )
    try:
        basetemp = preflight_directory(
            Path(__file__).resolve().parents[1] / "test-results" / "guarded"
        )
    except OSError:
        raise SystemExit(
            "Test temporary-directory preflight failed. Use the approved execution "
            "context; do not change permissions or skip tests."
        ) from None
    print(f"Test temporary directory: {basetemp}", flush=True)
    admin = create_engine(
        url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 5},
    )
    try:
        with admin.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname='bristo_phase2_test'")
            ).scalar()
            if not exists:
                connection.execute(text("CREATE DATABASE bristo_phase2_test"))
    except SQLAlchemyError:
        raise SystemExit(
            "Isolated PostgreSQL preflight failed. Check the existing local "
            "container and connection before starting the regression suite."
        ) from None
    finally:
        admin.dispose()
    env = os.environ.copy()
    env["TEST_DATABASE_URL"] = url.set(database="bristo_phase2_test").render_as_string(
        hide_password=False
    )
    env["MIGRATION_DATABASE_URL"] = env["TEST_DATABASE_URL"]
    runtime = make_url(settings.database_url)
    env["TEST_RUNTIME_DATABASE_URL"] = runtime.set(
        database="bristo_phase2_test"
    ).render_as_string(hide_password=False)
    return subprocess.call(
        [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(basetemp),
        ],
        env=env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
