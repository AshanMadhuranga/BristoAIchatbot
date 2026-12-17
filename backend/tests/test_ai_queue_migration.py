"""Frozen revision replay on disposable schemas and roles in the guarded test DB."""

import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from test_phase2 import engine  # noqa: F401

from app.models.base import Base
from app.services.ai_queue_security import secure_queue


@pytest.fixture
def installation(engine):  # noqa: F811
    assert engine.url.database == "bristo_phase2_test"
    suffix = uuid4().hex
    schema, role, consumer = (
        "webhook_test_" + suffix,
        "trial_runtime_" + suffix,
        "trial_consumer_" + suffix,
    )
    path = Path("migrations/versions/e827db39ac12_ai_queue_security.py")
    spec = importlib.util.spec_from_file_location("queue_revision", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    revision.RUNTIME_ROLE = role
    with engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        connection.exec_driver_sql(f'CREATE ROLE "{consumer}" NOLOGIN')
        connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        Base.metadata.create_all(connection)
        connection.exec_driver_sql(
            "ALTER TABLE integration_jobs DROP COLUMN failure_reason"
        )
        connection.execute(
            text("""INSERT INTO integration_jobs
            (id, integration, idempotency_key, status, attempts, is_test_data)
            VALUES (:id, 'other', 'fictional-existing-job', 'pending', 0, true)"""),
            {"id": uuid4()},
        )
        connection.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{schema}" TO "{consumer}"')
        connection.exec_driver_sql(f'GRANT SELECT ON integration_jobs TO "{consumer}"')
    yield engine, schema, role, consumer, revision
    with engine.begin() as connection:
        connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        connection.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
        connection.exec_driver_sql(f'DROP ROLE "{consumer}"')


def replay(connection, schema, revision, direction):
    connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
    with Operations.context(MigrationContext.configure(connection)):
        getattr(revision, direction)()


@pytest.mark.parametrize("role_present", [True, False])
def test_revision_round_trip(installation, role_present):
    db_engine, schema, role, consumer, revision = installation
    if role_present:
        with db_engine.begin() as connection:
            connection.exec_driver_sql(
                f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOCREATEROLE NOBYPASSRLS'
            )
    for direction in ("upgrade", "downgrade", "upgrade"):
        with db_engine.begin() as connection:
            replay(connection, schema, revision, direction)
        with db_engine.begin() as connection:
            connection.exec_driver_sql(f'SET LOCAL ROLE "{consumer}"')
            count = connection.scalar(
                text(f'SELECT count(*) FROM "{schema}".integration_jobs')
            )
            assert count == 1
        with db_engine.connect() as connection:
            assert (
                connection.scalar(
                    text(f'SELECT status FROM "{schema}".integration_jobs')
                )
                == "pending"
            )


@pytest.mark.parametrize("path", ["migration", "provisioning"])
def test_reject_createrole(installation, path):
    db_engine, schema, role, _, revision = installation
    with db_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN CREATEROLE')
    with pytest.raises(RuntimeError, match="elevated"), db_engine.begin() as connection:
        if path == "migration":
            replay(connection, schema, revision, "upgrade")
        else:
            connection.exec_driver_sql(
                f'ALTER TABLE "{schema}".integration_jobs ADD failure_reason varchar(32)'
            )
            secure_queue(connection.connection.driver_connection, schema, role)


@pytest.mark.parametrize(
    "existing", ["restrictive", "default_deny", "public_table", "public_column"]
)
def test_incompatible_security_fails_closed(installation, existing):
    db_engine, schema, role, consumer, revision = installation
    with db_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        if existing in {"restrictive", "default_deny"}:
            connection.exec_driver_sql(
                "ALTER TABLE integration_jobs ENABLE ROW LEVEL SECURITY"
            )
            if existing == "restrictive":
                connection.exec_driver_sql(
                    f'CREATE POLICY existing_consumer_policy ON integration_jobs TO "{consumer}" USING (false)'
                )
        elif existing == "public_table":
            connection.exec_driver_sql("GRANT SELECT ON integration_jobs TO PUBLIC")
        else:
            connection.exec_driver_sql(
                "GRANT SELECT (status) ON integration_jobs TO PUBLIC"
            )
    with (
        pytest.raises(RuntimeError, match="Queue security"),
        db_engine.begin() as connection,
    ):
        replay(connection, schema, revision, "upgrade")
    with db_engine.connect() as connection:
        assert (
            connection.scalar(text(f'SELECT count(*) FROM "{schema}".integration_jobs'))
            == 1
        )
        policies = (
            connection.execute(
                text("SELECT policyname FROM pg_policies WHERE schemaname=:schema"),
                {"schema": schema},
            )
            .scalars()
            .all()
        )
        assert "other_integrations" not in policies


def test_installer_idempotent(installation):
    db_engine, schema, role, _, revision = installation
    with db_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        replay(connection, schema, revision, "upgrade")
        secure_queue(connection.connection.driver_connection, schema, role)
        # Role and policies are identical after the frozen and current installers.
        assert (
            connection.scalar(
                text("SELECT count(*) FROM pg_policies WHERE schemaname=:schema"),
                {"schema": schema},
            )
            == 4
        )
