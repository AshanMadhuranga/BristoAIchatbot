"""Versioned discovery fenced to the latest inbound source."""

import sqlalchemy as sa
from alembic import op
from psycopg import sql

revision = "d64b218af903"
down_revision = "a643ff02b17d"
branch_labels = None
depends_on = None
RUNTIME_ROLE = "bristo_runtime"


def install_guards(connection, schema):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
        OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname=%s AND c.relname IN ('conversations','ai_processing') AND c.relowner=r.oid)
        FROM pg_roles r WHERE rolname=%s""",
        (schema, RUNTIME_ROLE),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for conversation discovery")
    body = """DECLARE source_id uuid; source_body text; latest uuid; BEGIN
      IF TG_OP='INSERT' THEN
        IF NEW.discovery_state IS NOT NULL OR NEW.discovery_version <> 0 THEN
          RAISE EXCEPTION 'New discovery must start empty';
        END IF;
        RETURN NEW;
      END IF;
      IF to_jsonb(NEW.discovery_state) IS DISTINCT FROM to_jsonb(OLD.discovery_state) THEN
        IF NEW.discovery_version <> OLD.discovery_version+1 THEN RAISE EXCEPTION 'Discovery version must advance'; END IF;
        IF NEW.discovery_state IS NULL THEN
          IF current_user=TG_ARGV[0] THEN RAISE EXCEPTION 'Operator retirement required'; END IF;
          RETURN NEW;
        END IF;
        IF NEW.staff_owned OR NEW.status <> 'open'
          OR NEW.discovery_state->>'schema_version' IS DISTINCT FROM '1'
          OR (NEW.discovery_state->>'state_version')::integer IS DISTINCT FROM NEW.discovery_version
          OR (NEW.discovery_state->>'ownership_generation')::integer IS DISTINCT FROM NEW.ownership_generation
        THEN RAISE EXCEPTION 'Invalid discovery state'; END IF;
        source_id := (NEW.discovery_state->>'source_message_id')::uuid;
        EXECUTE format('SELECT body FROM %I.messages WHERE id=$1 AND conversation_id=$2 AND direction=''inbound''',TG_TABLE_SCHEMA)
          INTO source_body USING source_id,NEW.id;
        EXECUTE format('SELECT id FROM %I.messages WHERE conversation_id=$1 AND direction=''inbound'' ORDER BY CASE WHEN provider_timestamp <= created_at+interval ''5 minutes'' THEN provider_timestamp ELSE created_at END DESC, coalesce(acceptance_sequence,0) DESC,id DESC LIMIT 1',TG_TABLE_SCHEMA)
          INTO latest USING NEW.id;
        IF source_body IS NULL OR latest IS DISTINCT FROM source_id
          OR NEW.discovery_state->>'source_hash' IS DISTINCT FROM encode(sha256(convert_to(source_body,'UTF8')),'hex')
        THEN RAISE EXCEPTION 'Discovery source is not current'; END IF;
      ELSIF NEW.discovery_version <> OLD.discovery_version THEN
        RAISE EXCEPTION 'Discovery version requires state change';
      END IF;
      RETURN NEW; END"""
    connection.execute(
        sql.SQL(
            "CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
        ).format(sql.Identifier(schema, "guard_discovery"), sql.Literal(body))
    )
    connection.execute(
        sql.SQL(
            "CREATE TRIGGER guard_discovery BEFORE INSERT OR UPDATE ON {} FOR EACH ROW EXECUTE FUNCTION {}({})"
        ).format(
            sql.Identifier(schema, "conversations"),
            sql.Identifier(schema, "guard_discovery"),
            sql.Literal(RUNTIME_ROLE),
        )
    )
    connection.execute(
        sql.SQL("REVOKE ALL ON FUNCTION {}() FROM PUBLIC").format(
            sql.Identifier(schema, "guard_discovery")
        )
    )


def upgrade():
    op.add_column(
        "conversations",
        sa.Column(
            "discovery_version", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "conversations", sa.Column("discovery_state", sa.JSON(none_as_null=True))
    )
    op.add_column("ai_processing", sa.Column("discovery_version", sa.Integer()))
    op.create_check_constraint(
        "discovery_version_nonnegative", "conversations", "discovery_version >= 0"
    )
    connection = op.get_bind()
    install_guards(
        connection.connection.driver_connection,
        connection.exec_driver_sql("SELECT current_schema()").scalar_one(),
    )


def downgrade():
    connection = op.get_bind()
    connection.exec_driver_sql(
        "LOCK TABLE conversations, ai_processing IN ACCESS EXCLUSIVE MODE"
    )
    if connection.exec_driver_sql(
        "SELECT EXISTS(SELECT 1 FROM conversations WHERE discovery_state IS NOT NULL) OR EXISTS(SELECT 1 FROM ai_processing WHERE discovery_version IS NOT NULL)"
    ).scalar():
        raise RuntimeError(
            "Export and explicitly retire discovery audit data before downgrade"
        )
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    connection.exec_driver_sql(
        f'DROP TRIGGER guard_discovery ON "{schema}".conversations'
    )
    connection.exec_driver_sql(f'DROP FUNCTION "{schema}".guard_discovery()')
    op.drop_constraint("discovery_version_nonnegative", "conversations", type_="check")
    op.drop_column("ai_processing", "discovery_version")
    op.drop_column("conversations", "discovery_state")
    op.drop_column("conversations", "discovery_version")
