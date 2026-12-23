"""Two disposable PostgreSQL instances; existing development containers stay untouched.

Runs unchanged M4.5A and PostgreSQL guards with process-only test credentials.
"""

import os
import secrets
import socket
import subprocess
import sys
import time
from uuid import uuid4

from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError

from app.evaluation.config import require_offline


def main():
    require_offline()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 5546))
    image = "pgvector/pgvector:pg16"
    subprocess.run(
        ["docker", "image", "inspect", image], check=True, capture_output=True
    )
    name = "bristo-m45b-regression-" + uuid4().hex
    env = os.environ.copy()
    password, runtime_password = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    env["POSTGRES_PASSWORD"] = password
    url = URL.create(
        "postgresql+psycopg",
        username="postgres",
        password=password,
        host="127.0.0.1",
        port=5546,
        database="postgres",
    )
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
                "bristo.m45b.validation=true",
                "--publish",
                "127.0.0.1:5546:5432",
                "--env",
                "POSTGRES_PASSWORD",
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
                    with engine.connect() as connection:
                        assert (
                            connection.scalar(text("SELECT current_database()"))
                            == "postgres"
                        )
                    break
                except OperationalError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(
                            "Disposable regression PostgreSQL readiness deadline exceeded"
                        ) from None
                    time.sleep(0.2)
            with engine.raw_connection() as wrapper:
                connection = wrapper.driver_connection
                connection.execute(
                    sql.SQL(
                        "CREATE ROLE bristo_runtime LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                    ).format(sql.Literal(runtime_password))
                )
                connection.commit()
            with engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as connection:
                # Match the existing provision_runtime database baseline. Fresh
                # PostgreSQL grants TEMPORARY to PUBLIC by default; per-schema
                # test grants cannot remove that inherited database privilege.
                connection.exec_driver_sql("CREATE DATABASE bristo_phase2_test")
                connection.exec_driver_sql(
                    "REVOKE CREATE, TEMPORARY ON DATABASE bristo_phase2_test FROM PUBLIC"
                )
                connection.exec_driver_sql(
                    "GRANT CONNECT ON DATABASE bristo_phase2_test TO bristo_runtime"
                )
        finally:
            engine.dispose()
        baseline = create_engine(
            url.set(database="bristo_phase2_test"), hide_parameters=True
        )
        try:
            with baseline.begin() as connection:
                assert (
                    connection.scalar(text("SELECT current_database()"))
                    == "bristo_phase2_test"
                )
                connection.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                assert not connection.scalar(
                    text(
                        "SELECT has_database_privilege('bristo_runtime', current_database(), 'TEMPORARY')"
                    )
                )
                assert not connection.scalar(
                    text(
                        "SELECT has_database_privilege('bristo_runtime', current_database(), 'CREATE')"
                    )
                )
            print(
                "Disposable regression database CREATE/TEMP baseline verified.",
                flush=True,
            )
        finally:
            baseline.dispose()
        # bristo_local is only the existing runner's configuration sentinel.
        # That runner verifies bristo_phase2_test on this fresh isolated server.
        env["MIGRATION_DATABASE_URL"] = url.set(
            database="bristo_local"
        ).render_as_string(hide_password=False)
        env["DATABASE_URL"] = url.set(
            database="bristo_local",
            username="bristo_runtime",
            password=runtime_password,
        ).render_as_string(hide_password=False)
        env["PYTHONUNBUFFERED"] = "1"
        result = subprocess.call([sys.executable, "tests/run_m45a.py"], env=env)
        if result == 0:
            checks = env.copy()
            checks["MIGRATION_DATABASE_URL"] = url.set(
                database="bristo_phase2_test"
            ).render_as_string(hide_password=False)
            checks["DATABASE_URL"] = url.set(
                database="bristo_phase2_test",
                username="bristo_runtime",
                password=runtime_password,
            ).render_as_string(hide_password=False)
            for args in (("upgrade", "head"), ("current",), ("check",)):
                subprocess.run(
                    [sys.executable, "-m", "alembic", *args], env=checks, check=True
                )
        return result
    finally:
        stopped = subprocess.run(
            ["docker", "stop", "--time", "5", name], check=False, capture_output=True
        )
        if stopped.returncode:
            print(
                "Disposable regression container cleanup needs private inspection.",
                file=sys.stderr,
            )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:  # noqa: BLE001 -- never expose generated credentials or SQL
        raise SystemExit(
            "M4.5B validation setup failed; check cached image and isolated ports privately."
        ) from None
