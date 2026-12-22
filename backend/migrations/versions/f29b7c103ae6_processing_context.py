"""Frozen claim authorization and identifiable discovery proposal rejection."""

import importlib.util
from pathlib import Path

from alembic import op
from psycopg import sql

revision = "f29b7c103ae6"
down_revision = "e17c6a42b905"
branch_labels = depends_on = None
RUNTIME_ROLE = "bristo_runtime"


def install_guards(connection, schema):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
        OR has_parameter_privilege(r.oid,'session_replication_role','SET')
        OR EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid)
        OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname=%s AND c.relname IN ('conversations','ai_processing','messages') AND c.relowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname=%s AND p.proname IN ('guard_discovery','guard_processing_format','guard_processing_source','discovery_state_valid','discovery_json_matches') AND p.proowner=r.oid)
        FROM pg_roles r WHERE rolname=%s""",
        (schema, schema, RUNTIME_ROLE),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for processing claims")
    installed = connection.execute(
        """SELECT count(*) FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE n.nspname=%s AND t.tgenabled='O' AND
        ((c.relname='conversations' AND t.tgname='guard_discovery' AND p.proname='guard_discovery')
        OR (c.relname='ai_processing' AND t.tgname='guard_processing_format' AND p.proname='guard_processing_format'))""",
        (schema,),
    ).fetchone()[0]
    if installed != 2:
        raise RuntimeError(
            "Enabled discovery guards required before processing migration"
        )
    processing = """DECLARE source record; conversation record; discovery_required boolean; BEGIN
      IF TG_OP='INSERT' THEN
        -- Same lock order as orchestration, including direct SQL/conflict paths.
        EXECUTE format('SELECT id,conversation_id,body,direction FROM %I.messages WHERE id=$1 FOR SHARE',TG_TABLE_SCHEMA)
          INTO source USING NEW.source_message_id;
        IF source.id IS NULL OR source.direction<>'inbound' THEN
          RAISE EXCEPTION 'Inbound claim source required' USING ERRCODE='42501'; END IF;
        EXECUTE format('SELECT discovery_version,discovery_state,ownership_generation FROM %I.conversations WHERE id=$1 FOR UPDATE',TG_TABLE_SCHEMA)
          INTO conversation USING source.conversation_id;
        IF NEW.status<>'running' OR NEW.outcome IS NOT NULL OR NEW.finished_at IS NOT NULL OR NEW.error_code IS NOT NULL
          OR coalesce(to_jsonb(NEW.result),'null'::jsonb)<>'null'::jsonb
          OR coalesce(to_jsonb(NEW.understanding),'null'::jsonb)<>'null'::jsonb
          OR coalesce(to_jsonb(NEW.usage),'null'::jsonb)<>'null'::jsonb
          OR NEW.source_hash IS DISTINCT FROM encode(sha256(convert_to(source.body,'UTF8')),'hex') THEN
          RAISE EXCEPTION 'Empty durable processing claim required' USING ERRCODE='42501'; END IF;
        EXECUTE format('SELECT EXISTS(SELECT 1 FROM %I.ai_processing p JOIN %I.messages m ON m.id=p.source_message_id WHERE m.conversation_id=$1 AND p.format_version=2)',TG_TABLE_SCHEMA,TG_TABLE_SCHEMA)
          INTO discovery_required USING source.conversation_id;
        IF NEW.format_version=1 AND (conversation.discovery_version<>0 OR conversation.discovery_state IS NOT NULL OR discovery_required OR NEW.discovery_version IS NOT NULL) THEN
          RAISE EXCEPTION 'Conversation processing format required' USING ERRCODE='42501'; END IF;
        IF NEW.format_version=2 AND NEW.discovery_version IS DISTINCT FROM conversation.discovery_version THEN
          RAISE EXCEPTION 'Current discovery binding required' USING ERRCODE='42501'; END IF;
        IF NEW.ownership_generation IS NULL AND NEW.format_version=1 THEN NEW.ownership_generation:=conversation.ownership_generation; END IF;
        IF NEW.ownership_generation IS DISTINCT FROM conversation.ownership_generation THEN
          RAISE EXCEPTION 'Current ownership binding required' USING ERRCODE='42501'; END IF;
      ELSE
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.format_version IS DISTINCT FROM OLD.format_version
          OR NEW.source_message_id IS DISTINCT FROM OLD.source_message_id OR NEW.source_hash IS DISTINCT FROM OLD.source_hash
          OR NEW.ownership_generation IS DISTINCT FROM OLD.ownership_generation OR NEW.provider IS DISTINCT FROM OLD.provider OR NEW.model IS DISTINCT FROM OLD.model THEN
          RAISE EXCEPTION 'Immutable processing identity' USING ERRCODE='42501'; END IF;
        IF OLD.status<>'running' AND (NEW.status IS DISTINCT FROM OLD.status OR NEW.discovery_version IS DISTINCT FROM OLD.discovery_version) THEN
          RAISE EXCEPTION 'Terminal claim cannot be replayed' USING ERRCODE='42501'; END IF;
        IF OLD.status='running' AND NEW.discovery_version IS DISTINCT FROM OLD.discovery_version
          AND (OLD.format_version<>2 OR NEW.discovery_version IS DISTINCT FROM OLD.discovery_version+1) THEN
          RAISE EXCEPTION 'Invalid discovery claim transition' USING ERRCODE='42501'; END IF;
      END IF;
      IF NEW.format_version=2 AND (NEW.discovery_version IS NULL OR NEW.discovery_version<0 OR NEW.ownership_generation IS NULL) THEN
        RAISE EXCEPTION 'Discovery claim binding required' USING ERRCODE='42501'; END IF;
      IF NEW.format_version=1 AND NEW.discovery_version IS NOT NULL THEN
        RAISE EXCEPTION 'Legacy claim cannot use discovery' USING ERRCODE='42501'; END IF;
      RETURN NEW; END"""
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog SET bristo.processing_policy='2' AS {}"
        ).format(
            sql.Identifier(schema, "guard_processing_format"), sql.Literal(processing)
        )
    )
    valid = sql.Identifier(schema, "discovery_state_valid").as_string(connection)
    discovery = """DECLARE source_id uuid; latest uuid; invalid boolean:=false; BEGIN
      IF TG_OP='INSERT' THEN
        invalid:=NEW.discovery_state IS NOT NULL OR NEW.discovery_version<>0;
      ELSIF to_jsonb(NEW.discovery_state) IS DISTINCT FROM to_jsonb(OLD.discovery_state) THEN
        invalid:=NEW.discovery_version<>OLD.discovery_version+1;
        IF NEW.discovery_state IS NULL THEN
          invalid:=invalid OR current_user=TG_ARGV[0];
        ELSE
          invalid:=invalid OR NOT __VALID__(to_jsonb(NEW.discovery_state),NEW.id,TG_TABLE_SCHEMA)
            OR NEW.staff_owned OR NEW.status<>'open'
            OR (NEW.discovery_state->>'state_version')::integer IS DISTINCT FROM NEW.discovery_version
            OR (NEW.discovery_state->>'ownership_generation')::integer IS DISTINCT FROM NEW.ownership_generation;
          IF NOT invalid THEN
            source_id:=(NEW.discovery_state->>'source_message_id')::uuid;
            EXECUTE format('SELECT id FROM %I.messages WHERE conversation_id=$1 AND direction=''inbound'' ORDER BY CASE WHEN provider_timestamp <= created_at+interval ''5 minutes'' THEN provider_timestamp ELSE created_at END DESC,coalesce(acceptance_sequence,0) DESC,id DESC LIMIT 1',TG_TABLE_SCHEMA) INTO latest USING NEW.id;
            invalid:=latest IS DISTINCT FROM source_id;
          END IF;
        END IF;
      ELSE invalid:=NEW.discovery_version<>OLD.discovery_version;
      END IF;
      IF invalid THEN RAISE EXCEPTION 'Invalid discovery proposal' USING ERRCODE='BD001',CONSTRAINT='discovery_proposal'; END IF;
      RETURN NEW; END""".replace("__VALID__", valid)
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
        ).format(sql.Identifier(schema, "guard_discovery"), sql.Literal(discovery))
    )
    source_guard = """DECLARE claimed boolean; BEGIN
      EXECUTE format('SELECT EXISTS(SELECT 1 FROM %I.ai_processing WHERE source_message_id=$1)',TG_TABLE_SCHEMA) INTO claimed USING OLD.id;
      IF claimed THEN RAISE EXCEPTION 'Immutable processing source conversation and direction' USING ERRCODE='42501'; END IF;
      RETURN NEW; END"""
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
        ).format(
            sql.Identifier(schema, "guard_processing_source"), sql.Literal(source_guard)
        )
    )
    connection.execute(
        sql.SQL("DROP TRIGGER IF EXISTS guard_processing_source ON {}").format(
            sql.Identifier(schema, "messages")
        )
    )
    connection.execute(
        sql.SQL(
            "CREATE TRIGGER guard_processing_source BEFORE UPDATE OF conversation_id,direction ON {} FOR EACH ROW WHEN (OLD.conversation_id IS DISTINCT FROM NEW.conversation_id OR OLD.direction IS DISTINCT FROM NEW.direction) EXECUTE FUNCTION {}()"
        ).format(
            sql.Identifier(schema, "messages"),
            sql.Identifier(schema, "guard_processing_source"),
        )
    )
    for name in (
        "guard_processing_format",
        "guard_discovery",
        "guard_processing_source",
    ):
        connection.execute(
            sql.SQL("REVOKE ALL ON FUNCTION {}() FROM PUBLIC").format(
                sql.Identifier(schema, name)
            )
        )
    for table in ("conversations", "ai_processing", "messages"):
        connection.execute(
            sql.SQL("REVOKE DELETE,TRUNCATE,TRIGGER ON {} FROM PUBLIC").format(
                sql.Identifier(schema, table)
            )
        )
        if unsafe is not None:
            connection.execute(
                sql.SQL("REVOKE DELETE,TRUNCATE,TRIGGER ON {} FROM {}").format(
                    sql.Identifier(schema, table), sql.Identifier(RUNTIME_ROLE)
                )
            )


def upgrade():
    bind = op.get_bind()
    # No record rewrite: historical rows are validated on use, never relabelled.
    bind.exec_driver_sql("SET LOCAL lock_timeout='2s'")
    bind.exec_driver_sql(
        "LOCK TABLE messages,conversations,ai_processing IN ACCESS EXCLUSIVE MODE"
    )
    install_guards(
        bind.connection.driver_connection,
        bind.exec_driver_sql("SELECT current_schema()").scalar_one(),
    )


def downgrade():
    bind = op.get_bind()
    bind.exec_driver_sql("SET LOCAL lock_timeout='2s'")
    bind.exec_driver_sql(
        "LOCK TABLE messages,conversations,ai_processing IN ACCESS EXCLUSIVE MODE"
    )
    # Explicit downgrade must not silently remove an active conversation boundary.
    if bind.exec_driver_sql(
        "SELECT EXISTS(SELECT 1 FROM conversations WHERE discovery_version<>0) OR EXISTS(SELECT 1 FROM ai_processing WHERE format_version=2)"
    ).scalar():
        raise RuntimeError(
            "Export and explicitly retire discovery audit data before downgrade"
        )
    schema = bind.exec_driver_sql("SELECT current_schema()").scalar_one()
    raw = bind.connection.driver_connection
    raw.execute(
        sql.SQL("DROP TRIGGER guard_processing_source ON {}").format(
            sql.Identifier(schema, "messages")
        )
    )
    raw.execute(
        sql.SQL("DROP FUNCTION {}()").format(
            sql.Identifier(schema, "guard_processing_source")
        )
    )
    path = Path(__file__).with_name("e17c6a42b905_discovery_integrity.py")
    spec = importlib.util.spec_from_file_location("processing_previous_revision", path)
    previous = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(previous)
    previous.RUNTIME_ROLE = RUNTIME_ROLE
    previous.install_guards(
        bind.connection.driver_connection,
        bind.exec_driver_sql("SELECT current_schema()").scalar_one(),
    )
    # CREATE OR REPLACE preserves old function settings unless RESET explicitly.
    schema = bind.exec_driver_sql("SELECT current_schema()").scalar_one()
    bind.connection.driver_connection.execute(
        sql.SQL("ALTER FUNCTION {}() RESET bristo.processing_policy").format(
            sql.Identifier(schema, "guard_processing_format")
        )
    )
