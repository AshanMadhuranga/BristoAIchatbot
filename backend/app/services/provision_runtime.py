"""Idempotent local-only role setup. Never prints credentials or modifies data."""

import os
import secrets
from pathlib import Path

from dotenv import dotenv_values, set_key
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings

ROLE = "bristo_runtime"
WRITE_TABLES = (
    "customers",
    "customer_channel_identities",
    "conversations",
    "messages",
    "storage_objects",
    "whatsapp_outbound",
    "whatsapp_receipts",
    "ai_processing",
)
READ_TABLES = (
    "products",
    "product_variants",
    "product_aliases",
    "support_tickets",
    "knowledge_documents",
    "knowledge_chunks",
    "knowledge_revisions",
    "knowledge_publications",
    "knowledge_review_events",
)


def grant_runtime(connection, schema="public"):
    """Call after each migration; no blanket rights on future tables."""
    from app.services.knowledge_security import validate_runtime

    validate_runtime(connection, schema)
    has_format = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema=%s AND table_name='ai_processing' AND column_name='format_version')",
        (schema,),
    ).fetchone()[0]
    if has_format:
        enabled = connection.execute(
            """SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND t.tgname IN ('guard_discovery','guard_processing_format','guard_processing_source') AND t.tgenabled='O'""",
            (schema,),
        ).fetchone()[0]
        if enabled != 3:
            raise RuntimeError(
                "Discovery integrity migration required before runtime provisioning"
            )
        policy = connection.execute(
            "SELECT coalesce(proconfig @> ARRAY['bristo.processing_policy=2'],false) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=%s AND p.proname='guard_processing_format' AND p.pronargs=0",
            (schema,),
        ).fetchone()
        if not policy or not policy[0]:
            raise RuntimeError(
                "Processing claim migration required before runtime provisioning"
            )
        for name, args in (
            ("discovery_json_matches", "jsonb,jsonb,integer"),
            ("discovery_state_valid", "jsonb,uuid,text"),
        ):
            connection.execute(
                sql.SQL("GRANT EXECUTE ON FUNCTION {}.{}({}) TO {}").format(
                    sql.Identifier(schema),
                    sql.Identifier(name),
                    sql.SQL(args),
                    sql.Identifier(ROLE),
                )
            )
    if schema != "public" and not schema.startswith("webhook_test_"):
        raise ValueError("Unexpected schema")
    connection.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            sql.Identifier(schema), sql.Identifier(ROLE)
        )
    )
    for table in (*WRITE_TABLES, *READ_TABLES, "audit_logs", "integration_jobs"):
        exists = connection.execute(
            "SELECT to_regclass(%s)", (f"{schema}.{table}",)
        ).fetchone()[0]
        if not exists:
            continue
        rights = "SELECT, INSERT, UPDATE" if table in WRITE_TABLES else "SELECT"
        if table in {"ai_processing", "conversations", "messages"}:
            connection.execute(
                sql.SQL(
                    "REVOKE DELETE,TRUNCATE,TRIGGER ON {}.{} FROM PUBLIC,{}"
                ).format(
                    sql.Identifier(schema), sql.Identifier(table), sql.Identifier(ROLE)
                )
            )
        if table == "storage_objects":
            connection.execute(
                sql.SQL("REVOKE TRUNCATE ON {}.{} FROM PUBLIC, {}").format(
                    sql.Identifier(schema), sql.Identifier(table), sql.Identifier(ROLE)
                )
            )
        if table in {
            "product_variants",
            "product_aliases",
            "knowledge_documents",
            "knowledge_chunks",
            "knowledge_revisions",
            "knowledge_publications",
            "knowledge_review_events",
        }:
            connection.execute(
                sql.SQL("REVOKE ALL ON {}.{} FROM {}").format(
                    sql.Identifier(schema), sql.Identifier(table), sql.Identifier(ROLE)
                )
            )
        if table in {
            "product_variants",
            "product_aliases",
            "knowledge_documents",
            "knowledge_chunks",
            "knowledge_revisions",
            "knowledge_publications",
            "knowledge_review_events",
        }:
            columns = connection.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
                (schema, table),
            ).fetchall()
            for (column,) in columns:
                connection.execute(
                    sql.SQL(
                        "REVOKE INSERT ({}), UPDATE ({}), REFERENCES ({}) ON {}.{} FROM PUBLIC, {}"
                    ).format(
                        sql.Identifier(column),
                        sql.Identifier(column),
                        sql.Identifier(column),
                        sql.Identifier(schema),
                        sql.Identifier(table),
                        sql.Identifier(ROLE),
                    )
                )
            connection.execute(
                sql.SQL(
                    "REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON {}.{} FROM PUBLIC"
                ).format(sql.Identifier(schema), sql.Identifier(table))
            )
        if table == "integration_jobs":
            from app.services.ai_queue_security import secure_queue

            secure_queue(connection, schema)
            continue
        if table == "audit_logs":
            rights = "INSERT"
        connection.execute(
            sql.SQL("GRANT {} ON TABLE {}.{} TO {}").format(
                sql.SQL(rights),
                sql.Identifier(schema),
                sql.Identifier(table),
                sql.Identifier(ROLE),
            )
        )
        if table == "audit_logs":
            # SQLAlchemy retrieves generated metadata with INSERT ... RETURNING.
            connection.execute(
                sql.SQL(
                    "GRANT SELECT (id, created_at, updated_at) ON {}.{} TO {}"
                ).format(
                    sql.Identifier(schema), sql.Identifier(table), sql.Identifier(ROLE)
                )
            )


def provision():
    settings = get_settings()
    local = make_url(settings.database_url)
    config_path = Path(".env.migrations")
    admin_value = dotenv_values(config_path).get("MIGRATION_DATABASE_URL")
    admin = make_url(admin_value or settings.database_url)
    if settings.app_env != "development" or any(
        u.host not in {"localhost", "127.0.0.1"} or u.database != "bristo_local"
        for u in (local, admin)
    ):
        raise RuntimeError(
            "Provisioning is restricted to the existing local development database"
        )
    if admin.username == ROLE:
        raise RuntimeError("Separate migration credentials required")
    if not admin_value:
        # Exclusive creation prevents overwriting an existing operator config.
        with config_path.open("x", encoding="utf-8") as output:
            output.write(
                "MIGRATION_DATABASE_URL="
                + admin.render_as_string(hide_password=False)
                + "\n"
            )
        os.chmod(config_path, 0o600)
    password = local.password if local.username == ROLE else secrets.token_urlsafe(48)
    engine = create_engine(admin, hide_parameters=True)
    with engine.raw_connection() as wrapper:
        connection = wrapper.driver_connection
        exists = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname=%s", (ROLE,)
        ).fetchone()
        if exists and local.username != ROLE:
            raise RuntimeError(
                "Existing runtime role requires its existing private DATABASE_URL; refusing credential rotation"
            )
        if not exists:
            # A copied template must never become a real runtime password.
            password = secrets.token_urlsafe(48)
            # Store a SCRAM verifier in SQL, never a plaintext password statement.
            verifier = connection.pgconn.encrypt_password(
                password.encode(), ROLE.encode(), b"scram-sha-256"
            ).decode()
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(ROLE), sql.Literal(verifier))
            )
        flags = connection.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname=%s",
            (ROLE,),
        ).fetchone()
        if (
            any(flags)
            or connection.execute(
                "SELECT 1 FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=%s)",
                (ROLE,),
            ).fetchone()
        ):
            raise RuntimeError(
                "Existing runtime role has unexpected elevated privileges"
            )
        # Persist generated credentials before committing role creation. A later
        # grant failure is recoverable by rerunning, without rotating/loss of secrets.
        runtime = admin.set(username=ROLE, password=password)
        set_key(".env", "DATABASE_URL", runtime.render_as_string(hide_password=False))
        os.chmod(".env", 0o600)
        connection.commit()
    for database in ("bristo_local", "bristo_phase2_test"):
        target = create_engine(admin.set(database=database), hide_parameters=True)
        with target.raw_connection() as wrapper:
            connection = wrapper.driver_connection
            # PUBLIC defaults must not accidentally grant CREATE/TEMP to runtime.
            connection.execute(
                sql.SQL("REVOKE CREATE, TEMPORARY ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(database)
                )
            )
            connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            connection.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(database), sql.Identifier(ROLE)
                )
            )
            grant_runtime(connection)
            connection.commit()
        target.dispose()
    runtime = admin.set(username=ROLE, password=password)
    check = create_engine(runtime, hide_parameters=True)
    with check.connect() as connection:
        assert connection.scalar(text("SELECT current_user")) == ROLE
    check.dispose()
    engine.dispose()
    print(
        "Runtime role provisioned; private runtime and migration configuration separated."
    )


if __name__ == "__main__":
    # Avoid tracebacks containing administrative SQL or connection context.
    try:
        provision()
    except Exception:  # noqa: BLE001 -- CLI boundary must not expose credentials
        raise SystemExit(
            "Runtime provisioning failed; inspect local configuration without printing secrets."
        ) from None
