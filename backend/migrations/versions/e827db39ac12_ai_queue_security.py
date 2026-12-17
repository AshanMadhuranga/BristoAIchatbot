"""Isolate runtime AI jobs and add sanitized queue diagnostics.

Security implementation is frozen in this revision. Keep it independent of app services.
"""

import sqlalchemy as sa
from alembic import op
from psycopg import sql

revision = "e827db39ac12"
down_revision = "ca314ff23011"
branch_labels = None
depends_on = None
RUNTIME_ROLE = "bristo_runtime"


def _install_security(connection, schema, role="bristo_runtime"):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR EXISTS
           (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
           OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                      WHERE n.nspname=%s AND c.relname='integration_jobs' AND c.relowner=r.oid)
           FROM pg_roles r WHERE rolname=%s""",
        (schema, role),
    ).fetchone()
    if unsafe is None or unsafe[0]:
        raise RuntimeError(
            "Queue runtime role must have no elevated or inherited rights"
        )
    # Take an exclusive lock before checking policies or grants so concurrent
    # security DDL cannot invalidate the compatibility decision.
    table = sql.Identifier(schema, "integration_jobs")
    connection.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(table))
    public_access = connection.execute(
        """SELECT EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(c.relacl) a
        WHERE n.nspname=%s AND c.relname='integration_jobs' AND a.grantee=0
        UNION ALL
        SELECT 1 FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(a.attacl) x
        WHERE n.nspname=%s AND c.relname='integration_jobs' AND x.grantee=0)""",
        (schema, schema),
    ).fetchone()[0]
    if public_access:
        raise RuntimeError(
            "Queue security requires explicit consumer grants before removing PUBLIC access"
        )
    policies = connection.execute(
        """SELECT policyname, roles, qual, with_check, permissive, cmd FROM pg_policies
        WHERE schemaname=%s AND tablename='integration_jobs'""",
        (schema,),
    ).fetchall()
    expected_names = {
        "ai_runtime_allow",
        "ai_runtime_boundary",
        "ai_runtime_insert",
        "other_integrations",
    }
    for name, roles, qual, check, permissive, command in policies:
        if name not in expected_names:
            raise RuntimeError(
                "Queue security requires administrator review of existing RLS policies"
            )
        if name == "other_integrations":
            expected = f"(CURRENT_USER <> '{role}'::name)"
            if (
                list(roles) != ["public"]
                or qual != expected
                or check != expected
                or permissive != "PERMISSIVE"
                or command != "ALL"
            ):
                raise RuntimeError(
                    "Queue security refuses incompatible existing consumer policy"
                )
        elif list(roles) != [role]:
            raise RuntimeError("Queue security refuses policies affecting other roles")
    rls = connection.execute(
        """SELECT relrowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname='integration_jobs'""",
        (schema,),
    ).fetchone()[0]
    if rls and "other_integrations" not in {row[0] for row in policies}:
        raise RuntimeError(
            "Queue security refuses to broaden an existing default-deny RLS installation"
        )
    connection.execute(
        sql.SQL("REVOKE ALL ON {} FROM PUBLIC, {}").format(table, sql.Identifier(role))
    )
    # Table-level REVOKE does not remove old column grants.
    columns = connection.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='integration_jobs'",
        (schema,),
    ).fetchall()
    for (column,) in columns:
        connection.execute(
            sql.SQL(
                "REVOKE SELECT ({}), INSERT ({}), UPDATE ({}), REFERENCES ({}) ON {} FROM PUBLIC, {}"
            ).format(*([sql.Identifier(column)] * 4), table, sql.Identifier(role))
        )
    connection.execute(
        sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(table)
    )
    # Restrictive policy remains effective even if other permissive policies exist.
    predicate = """integration = 'whatsapp_ai_draft' AND
        idempotency_key ~ '^whatsapp_ai_draft:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"""
    for name in ("ai_runtime_allow", "ai_runtime_boundary", "other_integrations"):
        connection.execute(
            sql.SQL("DROP POLICY IF EXISTS {} ON {}").format(
                sql.Identifier(name), table
            )
        )
    connection.execute(
        sql.SQL(
            "CREATE POLICY ai_runtime_allow ON {} TO {} USING (true) WITH CHECK (true)"
        ).format(table, sql.Identifier(role))
    )
    connection.execute(
        sql.SQL(
            "CREATE POLICY ai_runtime_boundary ON {} AS RESTRICTIVE TO {} USING ({}) WITH CHECK ({})"
        ).format(table, sql.Identifier(role), sql.SQL(predicate), sql.SQL(predicate))
    )
    # Preserve existing consumers' ACLs. Runtime can never satisfy this policy.
    connection.execute(
        sql.SQL(
            "CREATE POLICY other_integrations ON {} USING (current_user <> {}) WITH CHECK (current_user <> {})"
        ).format(table, sql.Literal(role), sql.Literal(role))
    )
    check = sql.SQL("""integration = 'whatsapp_ai_draft' AND status = 'pending' AND attempts = 0
        AND failure_reason IS NULL AND EXISTS (
        SELECT 1 FROM {} m WHERE 'whatsapp_ai_draft:' || m.id::text = idempotency_key
        AND m.direction='inbound' AND m.provider_scope LIKE 'whatsapp:%')""").format(
        sql.Identifier(schema, "messages")
    )
    connection.execute(
        sql.SQL("DROP POLICY IF EXISTS ai_runtime_insert ON {}").format(table)
    )
    connection.execute(
        sql.SQL(
            "CREATE POLICY ai_runtime_insert ON {} AS RESTRICTIVE FOR INSERT TO {} WITH CHECK ({})"
        ).format(table, sql.Identifier(role), check)
    )
    connection.execute(
        sql.SQL(
            "GRANT SELECT, INSERT, UPDATE (status, attempts, updated_at, failure_reason) ON {} TO {}"
        ).format(table, sql.Identifier(role))
    )


def _target():
    connection = op.get_bind()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    exists = connection.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname=:role"), {"role": RUNTIME_ROLE}
    ).scalar()
    return connection, schema, exists


def upgrade():
    op.add_column("integration_jobs", sa.Column("failure_reason", sa.String(32)))
    connection, schema, exists = _target()
    if exists:
        _install_security(connection.connection.driver_connection, schema, RUNTIME_ROLE)


def downgrade():
    connection, schema, exists = _target()
    raw = connection.connection.driver_connection
    table = sql.Identifier(schema, "integration_jobs")
    raw.execute(sql.SQL("DROP POLICY IF EXISTS ai_runtime_insert ON {}").format(table))
    if exists:
        raw.execute(
            sql.SQL("""CREATE POLICY ai_runtime_insert ON {} AS RESTRICTIVE
            FOR INSERT TO {} WITH CHECK (
            integration='whatsapp_ai_draft' AND status='pending' AND attempts=0
            AND EXISTS (SELECT 1 FROM {} m
            WHERE 'whatsapp_ai_draft:' || m.id::text = idempotency_key
            AND m.direction='inbound' AND m.provider_scope LIKE 'whatsapp:%'))""").format(
                table, sql.Identifier(RUNTIME_ROLE), sql.Identifier(schema, "messages")
            )
        )
    op.drop_column("integration_jobs", "failure_reason")
