"""Frozen discovery v1 schema and immutable processing format boundary.

No application imports: replay must not depend on future service changes.
"""

import json

import sqlalchemy as sa
from alembic import op
from psycopg import sql

revision = "e17c6a42b905"
down_revision = "d64b218af903"
branch_labels = depends_on = None
RUNTIME_ROLE = "bristo_runtime"


def contract():
    """Frozen JSON-schema subset implemented by discovery_json_matches."""
    uuid = {
        "type": "string",
        "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    }
    text = {"type": "string", "minLength": 1, "maxLength": 80}
    languages = {
        "type": "string",
        "enum": ["en", "si", "ta", "si-Latn", "si-en", "ta-en"],
    }
    info = {
        "type": "string",
        "enum": [
            "specifications",
            "warranty",
            "price",
            "delivery",
            "returns",
            "care",
            "cooking",
            "comparison",
            "availability",
            "order",
            "complaint",
            "general",
        ],
    }
    requirements = {
        "type": "array",
        "maxItems": 4,
        "uniqueItems": True,
        "items": {
            "type": "string",
            "enum": [
                "induction_required",
                "dishwasher_required",
                "budget_sensitive",
                "damaged_coating",
            ],
        },
    }

    def obj(properties, required=None):
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False,
        }

    prefs = {}
    for key, value in {
        "product": text,
        "size": {
            "type": "number",
            "minimum": 0,
            "exclusiveMinimum": True,
            "maximum": 200,
        },
        "coating": text,
        "intended_use": {
            "type": "string",
            "enum": ["frying", "curry", "hoppers", "general_cooking"],
        },
        "constraints": requirements,
        "requested_information": info,
        "language": languages,
        "market": {"type": "string", "minLength": 1, "maxLength": 32},
    }.items():
        fields = {
            "value": value,
            "source_message_id": uuid,
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "status": {"type": "string", "enum": ["confirmed", "inferred"]},
        }
        required = list(fields)
        if key == "product":
            fields.update(
                derived_from_variant=uuid, derived_from_source_message_id=uuid
            )
        prefs[key] = obj(fields, required)
    nullable_uuid = {**uuid, "type": ["string", "null"]}
    fields = {
        "schema_version": {"type": "integer", "enum": [1]},
        "state_version": {"type": "integer", "minimum": 1},
        "ownership_generation": {"type": "integer", "minimum": 0},
        "source_message_id": uuid,
        "source_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "detected_language": languages,
        "response_language": languages,
        "language_explicit": {"type": "boolean"},
        "intent": {
            "type": "string",
            "enum": [
                "product_information",
                "general",
                "price",
                "availability",
                "order",
                "policy",
                "refund",
                "complaint",
                "sensitive",
                "unsupported",
            ],
        },
        "requested_information": info,
        "phase": {"type": "string", "enum": ["active", "closed"]},
        "market": {"type": "string", "minLength": 1, "maxLength": 32},
        "preferences": obj(prefs, []),
        "selected_variant_id": nullable_uuid,
        "selected_product_id": nullable_uuid,
        "product_family_id": nullable_uuid,
        "category_id": nullable_uuid,
        "candidate_variants": {
            "type": "array",
            "maxItems": 20,
            "uniqueItems": True,
            "items": uuid,
        },
        "comparison_variants": {
            "type": "array",
            "maxItems": 2,
            "uniqueItems": True,
            "items": uuid,
        },
        "pending_clarification": {
            "type": ["string", "null"],
            "enum": [None, "size", "product", "coating", "market", "conflict"],
        },
        "product_query": {"type": ["string", "null"], "maxLength": 256},
    }
    required = list(fields)
    fields["language_origin"] = {"type": "string", "enum": ["customer_profile"]}
    return obj(fields, required)


def install_guards(connection, schema):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
      OR has_parameter_privilege(r.oid,'session_replication_role','SET')
      OR EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid)
      OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname IN ('conversations','ai_processing') AND c.relowner=r.oid)
      OR EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname=%s AND p.proname IN ('guard_discovery','guard_processing_format','discovery_state_valid','discovery_json_matches') AND p.proowner=r.oid)
      FROM pg_roles r WHERE rolname=%s""",
        (schema, schema, RUNTIME_ROLE),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for discovery integrity")
    shape = sql.Identifier(schema, "discovery_json_matches").as_string(connection)
    valid = sql.Identifier(schema, "discovery_state_valid").as_string(connection)
    body = """DECLARE kind text; key text; item jsonb; BEGIN
      IF depth>16 THEN RETURN false; END IF;
      kind:=jsonb_typeof(value);
      IF kind IS NULL OR NOT (spec->'type' = to_jsonb(kind) OR spec->'type' @> to_jsonb(ARRAY[kind])) THEN RETURN false; END IF;
      IF spec ? 'enum' AND NOT (spec->'enum' @> jsonb_build_array(value)) THEN RETURN false; END IF;
      IF kind='null' THEN RETURN true; END IF;
      IF kind='object' THEN
        IF NOT value ?& ARRAY(SELECT jsonb_array_elements_text(spec->'required')) THEN RETURN false; END IF;
        FOR key,item IN SELECT * FROM jsonb_each(value) LOOP
          IF NOT (spec->'properties' ? key) OR NOT __SHAPE__(spec->'properties'->key,item,depth+1) THEN RETURN false; END IF;
        END LOOP;
      ELSIF kind='array' THEN
        IF jsonb_array_length(value)>coalesce((spec->>'maxItems')::integer,100) THEN RETURN false; END IF;
        IF spec->>'uniqueItems'='true' AND (SELECT count(*)<>count(DISTINCT x) FROM jsonb_array_elements(value) x) THEN RETURN false; END IF;
        FOR item IN SELECT * FROM jsonb_array_elements(value) LOOP
          IF NOT __SHAPE__(spec->'items',item,depth+1) THEN RETURN false; END IF;
        END LOOP;
      ELSIF kind='string' THEN
        IF length(value#>>'{}')<coalesce((spec->>'minLength')::integer,0) OR length(value#>>'{}')>coalesce((spec->>'maxLength')::integer,10000)
          OR (spec ? 'pattern' AND NOT (value#>>'{}') ~ (spec->>'pattern')) THEN RETURN false; END IF;
      ELSIF kind='number' THEN
        IF spec->>'type'='integer' AND NOT (value#>>'{}') ~ '^[0-9]+$' THEN RETURN false; END IF;
        IF spec->>'exclusiveMinimum'='true' AND (value#>>'{}')::numeric <= (spec->>'minimum')::numeric THEN RETURN false; END IF;
        IF (spec ? 'minimum' AND (value#>>'{}')::numeric<(spec->>'minimum')::numeric)
          OR (spec ? 'maximum' AND (value#>>'{}')::numeric>(spec->>'maximum')::numeric) THEN RETURN false; END IF;
      END IF;
      RETURN true;
    EXCEPTION WHEN data_exception THEN RETURN false; END""".replace("__SHAPE__", shape)
    # JSON's integer is a refinement of PostgreSQL jsonb's number type.
    body = body.replace(
        "kind:=jsonb_typeof(value);",
        "kind:=jsonb_typeof(value); IF kind='number' AND spec->>'type'='integer' THEN kind:='integer'; END IF;",
    )
    body = body.replace(
        "ELSIF kind='number' THEN", "ELSIF kind IN ('number','integer') THEN"
    )
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}(spec jsonb,value jsonb,depth integer DEFAULT 0) RETURNS boolean LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS {}"
        ).format(sql.Identifier(schema, "discovery_json_matches"), sql.Literal(body))
    )
    body = """DECLARE data_schema jsonb:=__SPEC__::jsonb; pref jsonb; origin uuid; head record; candidate record; selected uuid; BEGIN
      IF NOT __SHAPE__(data_schema,data,0) THEN RETURN false; END IF;
      EXECUTE format('SELECT id,body,CASE WHEN provider_timestamp <= created_at+interval ''5 minutes'' THEN provider_timestamp ELSE created_at END AS effective,coalesce(acceptance_sequence,0) AS seq FROM %I.messages WHERE id=$1 AND conversation_id=$2 AND direction=''inbound''',ns)
        INTO head USING (data->>'source_message_id')::uuid,conversation_id;
      IF head.id IS NULL OR data->>'source_hash' IS DISTINCT FROM encode(sha256(convert_to(head.body,'UTF8')),'hex') THEN RETURN false; END IF;
      FOR pref IN SELECT value FROM jsonb_each(data->'preferences') LOOP
        FOR origin IN SELECT (pref->>'source_message_id')::uuid UNION SELECT (pref->>'derived_from_source_message_id')::uuid WHERE pref ? 'derived_from_source_message_id' LOOP
          EXECUTE format('SELECT id FROM %I.messages WHERE id=$1 AND conversation_id=$2 AND direction=''inbound'' AND (CASE WHEN provider_timestamp <= created_at+interval ''5 minutes'' THEN provider_timestamp ELSE created_at END,coalesce(acceptance_sequence,0),id) <= ($3,$4,$5)',ns)
            INTO selected USING origin,conversation_id,head.effective,head.seq,head.id;
          IF selected IS NULL THEN RETURN false; END IF;
        END LOOP;
        IF pref ? 'derived_from_variant' THEN
          EXECUTE format('SELECT id FROM %I.product_variants WHERE id=$1',ns) INTO selected USING (pref->>'derived_from_variant')::uuid;
          IF selected IS NULL THEN RETURN false; END IF;
        END IF;
      END LOOP;
      IF jsonb_array_length(data->'comparison_variants') NOT IN (0,2) OR NOT ((data->'candidate_variants') @> (data->'comparison_variants')) THEN RETURN false; END IF;
      FOR origin IN SELECT jsonb_array_elements_text(data->'candidate_variants')::uuid LOOP
        EXECUTE format('SELECT id,product_id,market,size_cm,coating FROM %I.product_variants WHERE id=$1',ns) INTO candidate USING origin;
        IF candidate.id IS NULL OR candidate.market IS DISTINCT FROM data->>'market' THEN RETURN false; END IF;
        IF (data->'preferences' ? 'size' AND (data->'preferences'->'size'->>'value')::numeric<>candidate.size_cm)
          OR (data->'preferences' ? 'coating' AND lower(data->'preferences'->'coating'->>'value')<>lower(candidate.coating)) THEN RETURN false; END IF;
        IF data->>'selected_variant_id'=origin::text THEN
          IF data->>'selected_product_id' IS DISTINCT FROM candidate.product_id::text
            OR data->>'product_family_id' IS DISTINCT FROM candidate.product_id::text
            OR data->'candidate_variants' <> jsonb_build_array(origin::text)
            OR data->'comparison_variants' <> '[]'::jsonb OR data->'pending_clarification'<>'null'::jsonb
            OR (data->'preferences' ? 'size' AND (data->'preferences'->'size'->>'value')::numeric<>candidate.size_cm)
            OR (data->'preferences' ? 'coating' AND lower(data->'preferences'->'coating'->>'value')<>lower(candidate.coating))
          THEN RETURN false; END IF;
        END IF;
      END LOOP;
      IF data->>'selected_variant_id' IS NOT NULL AND NOT (data->'candidate_variants' @> jsonb_build_array(data->>'selected_variant_id')) THEN RETURN false; END IF;
      IF data->>'selected_variant_id' IS NULL AND data->>'selected_product_id' IS NOT NULL THEN RETURN false; END IF;
      RETURN true;
    EXCEPTION WHEN data_exception THEN RETURN false; END""".replace(
        "__SHAPE__", shape
    ).replace("__SPEC__", sql.Literal(json.dumps(contract())).as_string(connection))
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}(data jsonb,conversation_id uuid,ns text) RETURNS boolean LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS {}"
        ).format(sql.Identifier(schema, "discovery_state_valid"), sql.Literal(body))
    )
    body = """DECLARE source_id uuid; latest uuid; BEGIN
      IF TG_OP='INSERT' THEN
        IF NEW.discovery_state IS NOT NULL OR NEW.discovery_version<>0 THEN RAISE EXCEPTION 'New discovery must start empty'; END IF;
        RETURN NEW;
      END IF;
      IF to_jsonb(NEW.discovery_state) IS DISTINCT FROM to_jsonb(OLD.discovery_state) THEN
        IF NEW.discovery_version<>OLD.discovery_version+1 THEN RAISE EXCEPTION 'Discovery version must advance'; END IF;
        IF NEW.discovery_state IS NULL THEN
          IF current_user=TG_ARGV[0] THEN RAISE EXCEPTION 'Operator retirement required'; END IF;
          RETURN NEW;
        END IF;
        IF NOT __VALID__(to_jsonb(NEW.discovery_state),NEW.id,TG_TABLE_SCHEMA)
          OR NEW.staff_owned OR NEW.status<>'open'
          OR (NEW.discovery_state->>'state_version')::integer IS DISTINCT FROM NEW.discovery_version
          OR (NEW.discovery_state->>'ownership_generation')::integer IS DISTINCT FROM NEW.ownership_generation
        THEN RAISE EXCEPTION 'Invalid discovery state or provenance'; END IF;
        source_id:=(NEW.discovery_state->>'source_message_id')::uuid;
        EXECUTE format('SELECT id FROM %I.messages WHERE conversation_id=$1 AND direction=''inbound'' ORDER BY CASE WHEN provider_timestamp <= created_at+interval ''5 minutes'' THEN provider_timestamp ELSE created_at END DESC,coalesce(acceptance_sequence,0) DESC,id DESC LIMIT 1',TG_TABLE_SCHEMA) INTO latest USING NEW.id;
        IF latest IS DISTINCT FROM source_id THEN RAISE EXCEPTION 'Discovery source is not current'; END IF;
      ELSIF NEW.discovery_version<>OLD.discovery_version THEN RAISE EXCEPTION 'Discovery version requires state change'; END IF;
      RETURN NEW; END""".replace("__VALID__", valid)
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
        ).format(sql.Identifier(schema, "guard_discovery"), sql.Literal(body))
    )
    processing = """BEGIN
      IF TG_OP='UPDATE' AND (NEW.format_version IS DISTINCT FROM OLD.format_version
        OR (OLD.format_version=2 AND (NEW.id IS DISTINCT FROM OLD.id OR NEW.source_message_id IS DISTINCT FROM OLD.source_message_id OR NEW.source_hash IS DISTINCT FROM OLD.source_hash OR NEW.ownership_generation IS DISTINCT FROM OLD.ownership_generation OR NEW.provider IS DISTINCT FROM OLD.provider OR NEW.model IS DISTINCT FROM OLD.model))) THEN
        RAISE EXCEPTION 'Immutable processing format and source';
      END IF;
      IF NEW.format_version=2 AND (NEW.discovery_version IS NULL OR NEW.discovery_version<0 OR NEW.ownership_generation IS NULL) THEN RAISE EXCEPTION 'Discovery processing binding required'; END IF;
      IF NEW.format_version=1 AND NEW.discovery_version IS NOT NULL THEN RAISE EXCEPTION 'Legacy processing cannot claim discovery state'; END IF;
      RETURN NEW; END"""
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
        ).format(
            sql.Identifier(schema, "guard_processing_format"), sql.Literal(processing)
        )
    )
    connection.execute(
        sql.SQL("DROP TRIGGER IF EXISTS guard_processing_format ON {}").format(
            sql.Identifier(schema, "ai_processing")
        )
    )
    connection.execute(
        sql.SQL(
            "CREATE TRIGGER guard_processing_format BEFORE INSERT OR UPDATE ON {} FOR EACH ROW EXECUTE FUNCTION {}()"
        ).format(
            sql.Identifier(schema, "ai_processing"),
            sql.Identifier(schema, "guard_processing_format"),
        )
    )
    for name, args in (
        ("discovery_json_matches", "jsonb,jsonb,integer"),
        ("discovery_state_valid", "jsonb,uuid,text"),
        ("guard_processing_format", ""),
    ):
        connection.execute(
            sql.SQL("REVOKE ALL ON FUNCTION {}({}) FROM PUBLIC").format(
                sql.Identifier(schema, name), sql.SQL(args)
            )
        )
    if unsafe is not None:
        for name, args in (
            ("discovery_json_matches", "jsonb,jsonb,integer"),
            ("discovery_state_valid", "jsonb,uuid,text"),
        ):
            connection.execute(
                sql.SQL("GRANT EXECUTE ON FUNCTION {}({}) TO {}").format(
                    sql.Identifier(schema, name),
                    sql.SQL(args),
                    sql.Identifier(RUNTIME_ROLE),
                )
            )
        for table in ("conversations", "ai_processing"):
            connection.execute(
                sql.SQL("REVOKE TRIGGER,DELETE,TRUNCATE ON {} FROM PUBLIC,{}").format(
                    sql.Identifier(schema, table), sql.Identifier(RUNTIME_ROLE)
                )
            )
    # Existing installations must be reviewed, never silently rewritten.
    bad = connection.execute(
        sql.SQL(
            "SELECT EXISTS(SELECT 1 FROM {} WHERE discovery_state IS NOT NULL AND NOT {}(to_jsonb(discovery_state),id,%s))"
        ).format(
            sql.Identifier(schema, "conversations"),
            sql.Identifier(schema, "discovery_state_valid"),
        ),
        (schema,),
    ).fetchone()[0]
    if bad:
        raise RuntimeError(
            "Discovery integrity requires operator review of existing state"
        )


def upgrade():
    op.add_column(
        "ai_processing",
        sa.Column("format_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "processing_format_supported", "ai_processing", "format_version IN (1,2)"
    )
    bind = op.get_bind()
    bind.exec_driver_sql(
        "UPDATE ai_processing SET format_version=2 WHERE discovery_version IS NOT NULL"
    )
    install_guards(
        bind.connection.driver_connection,
        bind.exec_driver_sql("SELECT current_schema()").scalar_one(),
    )


def downgrade():
    bind = op.get_bind()
    bind.exec_driver_sql(
        "LOCK TABLE conversations,ai_processing IN ACCESS EXCLUSIVE MODE"
    )
    if bind.exec_driver_sql(
        "SELECT EXISTS(SELECT 1 FROM ai_processing WHERE format_version=2) OR EXISTS(SELECT 1 FROM conversations WHERE discovery_state IS NOT NULL)"
    ).scalar():
        raise RuntimeError(
            "Export and explicitly retire discovery audit data before downgrade"
        )
    schema = bind.exec_driver_sql("SELECT current_schema()").scalar_one()
    raw = bind.connection.driver_connection
    raw.execute(
        sql.SQL("DROP TRIGGER guard_processing_format ON {}").format(
            sql.Identifier(schema, "ai_processing")
        )
    )
    raw.execute(
        sql.SQL("DROP FUNCTION {}()").format(
            sql.Identifier(schema, "guard_processing_format")
        )
    )
    # Restoring the previous frozen revision is safe only after the guarded audit
    # retirement above. Import this immutable revision, never application services.
    import importlib.util
    from pathlib import Path

    path = Path(__file__).with_name("d64b218af903_conversation_discovery.py")
    spec = importlib.util.spec_from_file_location("discovery_previous_revision", path)
    previous = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(previous)
    raw.execute(
        sql.SQL("DROP TRIGGER guard_discovery ON {}").format(
            sql.Identifier(schema, "conversations")
        )
    )
    raw.execute(
        sql.SQL("DROP FUNCTION {}()").format(sql.Identifier(schema, "guard_discovery"))
    )
    previous.RUNTIME_ROLE = RUNTIME_ROLE
    previous.install_guards(raw, schema)
    for name, args in (
        ("discovery_state_valid", "jsonb,uuid,text"),
        ("discovery_json_matches", "jsonb,jsonb,integer"),
    ):
        raw.execute(
            sql.SQL("DROP FUNCTION {}({})").format(
                sql.Identifier(schema, name), sql.SQL(args)
            )
        )
    op.drop_constraint("processing_format_supported", "ai_processing", type_="check")
    op.drop_column("ai_processing", "format_version")
