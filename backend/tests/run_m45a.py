"""Run the guarded suite with a temporary, separate evaluation PostgreSQL instance.

Uses the cached image only, generated process-only credentials and tmpfs data.
Never touches normal containers, volumes, role credentials or private env files.
"""

import os
import secrets
import socket
import subprocess
import sys
import time
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError

from app.evaluation.config import DATABASE, OWNER, PORT, RUNTIME, require_offline


def main():
    require_offline()
    with socket.socket() as probe:
        probe.bind(
            ("127.0.0.1", PORT)
        )  # Fail, never replace an existing evaluation instance.
    image = "pgvector/pgvector:pg16"
    subprocess.run(
        ["docker", "image", "inspect", image], check=True, capture_output=True
    )
    name = "bristo-m45a-validation-" + uuid4().hex
    env = os.environ.copy()
    owner_password, runtime_password = (
        secrets.token_urlsafe(36),
        secrets.token_urlsafe(36),
    )
    env["POSTGRES_PASSWORD"] = owner_password
    url = URL.create(
        "postgresql+psycopg",
        username=OWNER,
        password=owner_password,
        host="127.0.0.1",
        port=PORT,
        database=DATABASE,
    )
    env["BRISTO_EVAL_ADMIN_DATABASE_URL"] = url.render_as_string(hide_password=False)
    env["BRISTO_EVAL_RUNTIME_DATABASE_URL"] = url.set(
        username=RUNTIME, password=runtime_password
    ).render_as_string(hide_password=False)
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
                "bristo.m45a.validation=true",
                "--publish",
                f"127.0.0.1:{PORT}:5432",
                "--env",
                "POSTGRES_USER=" + OWNER,
                "--env",
                "POSTGRES_DB=" + DATABASE,
                "--env",
                "POSTGRES_PASSWORD",
                "--tmpfs",
                "/var/lib/postgresql/data:rw",
                image,
            ],
            check=True,
            env=env,
            capture_output=True,
        )
        engine = create_engine(
            url, hide_parameters=True, connect_args={"connect_timeout": 2}
        )
        try:
            deadline = time.monotonic() + 40
            while True:
                try:
                    with engine.connect() as connection:
                        assert (
                            connection.scalar(text("SELECT current_database()"))
                            == DATABASE
                        )
                    break
                except OperationalError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(
                            "Evaluation PostgreSQL readiness deadline exceeded"
                        ) from None
                    time.sleep(0.2)
        finally:
            engine.dispose()
        env["PYTHONUNBUFFERED"] = "1"
        return subprocess.call([sys.executable, "tests/run_postgres.py"], env=env)
    finally:
        # Exactly our generated temporary container; no volume deletion or pruning.
        stopped = subprocess.run(
            ["docker", "stop", "--time", "5", name], check=False, capture_output=True
        )
        if stopped.returncode:
            print(
                "Evaluation validation container cleanup did not complete; inspect its generated name privately.",
                file=sys.stderr,
            )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:  # noqa: BLE001 -- never print generated credentials or SQL
        raise SystemExit(
            "M4.5A guarded validation failed; check cached image, local ports and durable test results."
        ) from None
