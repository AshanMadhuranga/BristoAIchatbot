"""Focused offline-only 4.5C validation on one generated tmpfs PostgreSQL instance."""

import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError

from app.evaluation.real_config import DATABASE, OWNER, PORT, offline_settings


def main():
    from run_postgres import preflight_directory

    offline_settings()
    basetemp = preflight_directory(Path("test-results/m45c-offline/guarded").resolve())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", PORT))
    image = "pgvector/pgvector:pg16"
    subprocess.run(
        ["docker", "image", "inspect", image], check=True, capture_output=True
    )
    name = "bristo-m45c-validation-" + uuid4().hex
    env = os.environ.copy()
    password, runtime_password = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    env["POSTGRES_PASSWORD"] = password
    url = URL.create(
        "postgresql+psycopg",
        username=OWNER,
        password=password,
        host="127.0.0.1",
        port=PORT,
        database=DATABASE,
    )
    env["BRISTO_REAL_EVAL_ADMIN_DATABASE_URL"] = url.render_as_string(
        hide_password=False
    )
    env["BRISTO_REAL_EVAL_RUNTIME_DATABASE_URL"] = url.set(
        username="bristo_runtime", password=runtime_password
    ).render_as_string(hide_password=False)
    env["PYTHONUNBUFFERED"] = "1"
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--detach",
                "--rm",
                "--pull=never",
                "--name",
                name,
                "--label",
                "bristo.m45c.validation=true",
                "--publish",
                "127.0.0.1:5547:5432",
                "--env",
                "POSTGRES_PASSWORD",
                "--env",
                "POSTGRES_USER=" + OWNER,
                "--env",
                "POSTGRES_DB=" + DATABASE,
                "--tmpfs",
                "/var/lib/postgresql/data:rw",
                image,
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        engine = create_engine(
            url, hide_parameters=True, connect_args={"connect_timeout": 2}
        )
        try:
            deadline = time.monotonic() + 40
            while True:
                try:
                    with engine.connect() as db:
                        assert db.scalar(text("SELECT current_database()")) == DATABASE
                        nonce = env.get("BRISTO_M45D_NONCE")
                        if nonce:
                            if len(nonce) != 32 or any(
                                c not in "0123456789abcdef" for c in nonce
                            ):
                                raise ValueError("Invalid disposable runner marker")
                            db.exec_driver_sql(
                                "ALTER DATABASE bristo_m45c_eval SET bristo.disposable_nonce = '"
                                + nonce
                                + "'"
                            )
                            db.commit()
                    break
                except OperationalError:
                    if time.monotonic() >= deadline:
                        raise ValueError(
                            "Disposable readiness deadline exceeded"
                        ) from None
                    time.sleep(0.2)
        finally:
            engine.dispose()
        args = sys.argv[1:] or [
            "tests/test_real_evaluation.py",
            "tests/test_request_continuity.py",
            "tests/test_conversation_intelligence.py::test_openai_conversation_contract_mock_transport_only",
        ]
        if args == ["--guarded-full"]:
            # Explicit future authorization only; never the default operation.
            return subprocess.call([sys.executable, "tests/run_m45b.py"], env=env)
        return subprocess.call(
            [
                sys.executable,
                "-m",
                "pytest",
                *args,
                "-v",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(basetemp),
            ],
            env=env,
        )
    finally:
        subprocess.run(
            ["docker", "stop", "--time", "5", name], check=False, capture_output=True
        )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:  # noqa: BLE001 -- never leak generated URLs or credentials
        raise SystemExit(
            "Focused 4.5C setup failed; no other containers targeted."
        ) from None
