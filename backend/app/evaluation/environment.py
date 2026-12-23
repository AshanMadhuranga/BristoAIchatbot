"""Provision only the dedicated evaluation instance, reusing frozen migrations."""

import os
import subprocess
import sys

from psycopg import sql
from sqlalchemy import create_engine

from app.evaluation.config import RUNTIME, check_connection, require_offline
from app.services.provision_runtime import grant_runtime


def engines(settings):
    require_offline()
    return tuple(
        create_engine(
            u,
            hide_parameters=True,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 5},
        )
        for u in settings.urls()
    )


def setup(settings):
    """Database is created by the separate container, not normal provisioning."""
    owner, runtime = engines(settings)
    try:
        with owner.connect() as connection:
            check_connection(connection)
        with owner.raw_connection() as wrapper:
            connection = wrapper.driver_connection
            if (
                connection.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname=%s", (RUNTIME,)
                ).fetchone()
                is None
            ):
                password = settings.urls()[1].password
                verifier = connection.pgconn.encrypt_password(
                    password.encode(),
                    RUNTIME.encode(),
                    b"scram-sha-256",
                ).decode()
                connection.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB "
                        "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                    ).format(sql.Identifier(RUNTIME), sql.Literal(verifier))
                )
                connection.commit()
        # Existing credentials must work; never rotate an existing role's secret.
        with runtime.connect() as connection:
            check_connection(connection)
        env = os.environ.copy()
        env["MIGRATION_DATABASE_URL"] = settings.urls()[0].render_as_string(
            hide_password=False
        )
        for args in (("upgrade", "head"), ("check",)):
            result = subprocess.run(
                [sys.executable, "-m", "alembic", *args],
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode:
                raise RuntimeError(
                    "Evaluation migration/check failed; no normal database targeted"
                )
        with owner.raw_connection() as wrapper:
            connection = wrapper.driver_connection
            connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            connection.execute(
                "REVOKE CREATE, TEMPORARY ON DATABASE bristo_m45_eval FROM PUBLIC"
            )
            grant_runtime(connection)
            connection.commit()
        return {"database": "bristo_m45_eval", "migration": "head", "provider": "mock"}
    finally:
        owner.dispose()
        runtime.dispose()
