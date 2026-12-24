"""Explicit 4.5C provisioning; no normal environment fallback or container control."""

import os
import subprocess
import sys

from psycopg import sql
from sqlalchemy import create_engine

from app.evaluation.real_config import (
    DATABASE,
    RUNTIME,
    check_identity,
    offline_settings,
)
from app.services.provision_runtime import grant_runtime


def engine_for(environment, *, admin=False):
    offline_settings()
    engine = create_engine(
        environment.url(admin=admin),
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    try:
        with engine.connect() as connection:
            check_identity(connection)
    except Exception:  # noqa: BLE001 -- connection errors may contain credentials
        engine.dispose()
        raise ValueError("Dedicated 4.5C connection failed") from None
    return engine


def setup(environment, *, check_only=False):
    owner = engine_for(environment, admin=True)
    try:
        if not check_only:
            with owner.raw_connection() as wrapper:
                connection = wrapper.driver_connection
                exists = connection.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname=%s", (RUNTIME,)
                ).fetchone()
                if not exists:
                    password = environment.url().password
                    verifier = connection.pgconn.encrypt_password(
                        password.encode(), RUNTIME.encode(), b"scram-sha-256"
                    ).decode()
                    connection.execute(
                        sql.SQL(
                            "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                        ).format(sql.Identifier(RUNTIME), sql.Literal(verifier))
                    )
                    connection.commit()
        runtime = engine_for(environment)
        runtime.dispose()  # Never rotate existing credentials to make setup pass.
        env = os.environ.copy()
        env["MIGRATION_DATABASE_URL"] = environment.url(admin=True).render_as_string(
            hide_password=False
        )
        for args in (("check",),) if check_only else (("upgrade", "head"), ("check",)):
            result = subprocess.run(
                [sys.executable, "-m", "alembic", *args],
                env=env,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                raise ValueError("Isolated migration validation failed")
        if not check_only:
            with owner.raw_connection() as wrapper:
                connection = wrapper.driver_connection
                connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                connection.execute(
                    sql.SQL(
                        "REVOKE CREATE, TEMPORARY ON DATABASE {} FROM PUBLIC"
                    ).format(sql.Identifier(DATABASE))
                )
                grant_runtime(connection)
                connection.commit()
        return {"database": DATABASE, "schema_drift": False, "paid_enabled": False}
    finally:
        owner.dispose()
