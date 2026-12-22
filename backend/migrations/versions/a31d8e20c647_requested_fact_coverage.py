"""Frozen optional requested-fact coverage contract; existing bindings stay intact."""

import importlib.util
import json
from pathlib import Path

from alembic import op
from psycopg import sql

revision = "a31d8e20c647"
down_revision = "f29b7c103ae6"
branch_labels = depends_on = None

VALIDATION_BODY = """DECLARE data_schema jsonb:=__SPEC__::jsonb; pref jsonb; origin uuid; head record; candidate record; selected uuid; BEGIN
      IF NOT __SHAPE__(data_schema,data,0) THEN RETURN false; END IF;
      IF jsonb_typeof(data->'requested_predicates')='array' AND jsonb_array_length(data->'requested_predicates')=0 THEN RETURN false; END IF;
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
    EXCEPTION WHEN data_exception THEN RETURN false; END"""


def contract(*, previous=False):
    path = Path(__file__).with_name("e17c6a42b905_discovery_integrity.py")
    spec = importlib.util.spec_from_file_location("coverage_previous_contract", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.contract()
    if not previous:
        result["properties"]["requested_predicates"] = {
            "type": ["array", "null"],
            "maxItems": 3,
            "uniqueItems": True,
            "items": {
                "type": "string",
                "enum": [
                    "size_cm",
                    "coating",
                    "warranty_months",
                    "price",
                    "returns_days",
                    "delivery_available",
                    "care",
                    "cooking",
                    "induction_compatible",
                    "dishwasher_safe",
                ],
            },
        }
    return result


def install_contract(connection, schema, *, previous=False):
    # Replace only the shape literal in the frozen validator. Source identity,
    # provenance, candidate constraints, search path and privileges are preserved.
    body = VALIDATION_BODY.replace(
        "__SHAPE__",
        sql.Identifier(schema, "discovery_json_matches").as_string(connection),
    ).replace(
        "__SPEC__",
        sql.Literal(json.dumps(contract(previous=previous))).as_string(connection),
    )
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}(data jsonb,conversation_id uuid,ns text) RETURNS boolean "
            "LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS {}"
        ).format(sql.Identifier(schema, "discovery_state_valid"), sql.Literal(body))
    )


def locked_connection():
    bind = op.get_bind()
    bind.exec_driver_sql("SET LOCAL lock_timeout='2s'")
    bind.exec_driver_sql(
        "LOCK TABLE messages,conversations,ai_processing IN ACCESS EXCLUSIVE MODE"
    )
    return bind


def upgrade():
    bind = locked_connection()
    install_contract(
        bind.connection.driver_connection,
        bind.exec_driver_sql("SELECT current_schema()").scalar_one(),
    )


def downgrade():
    bind = locked_connection()
    if bind.exec_driver_sql(
        "SELECT EXISTS(SELECT 1 FROM conversations WHERE discovery_state::jsonb ? 'requested_predicates') "
        "OR EXISTS(SELECT 1 FROM ai_processing WHERE understanding::jsonb->'discovery_state' ? 'requested_predicates')"
    ).scalar():
        raise RuntimeError(
            "Requested-fact audit data requires a reviewed retention and rollback plan"
        )
    install_contract(
        bind.connection.driver_connection,
        bind.exec_driver_sql("SELECT current_schema()").scalar_one(),
        previous=True,
    )
