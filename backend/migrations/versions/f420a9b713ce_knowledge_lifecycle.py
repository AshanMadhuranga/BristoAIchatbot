"""Immutable evidence revisions and explicit publications; legacy evidence stays unpublished."""

import sqlalchemy as sa
from alembic import op
from psycopg import sql

revision = "f420a9b713ce"
down_revision = "bc84a83c1fe2"
branch_labels = None
depends_on = None


def validate_runtime(connection, schema, role="bristo_runtime"):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
        OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname=%s AND c.relname IN
           ('knowledge_documents','knowledge_chunks','knowledge_revisions',
            'knowledge_publications','knowledge_review_events','storage_objects')
           AND c.relowner=r.oid)
        FROM pg_roles r WHERE rolname=%s""",
        (schema, role),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for knowledge evidence")


def install_guards(connection, schema):
    validate_runtime(connection, schema)
    connection.execute(
        sql.SQL("REVOKE TRUNCATE ON {} FROM PUBLIC").format(
            sql.Identifier(schema, "storage_objects")
        )
    )
    if connection.execute(
        "SELECT 1 FROM pg_roles WHERE rolname='bristo_runtime'"
    ).fetchone():
        connection.execute(
            sql.SQL("REVOKE TRUNCATE ON {} FROM bristo_runtime").format(
                sql.Identifier(schema, "storage_objects")
            )
        )
    # Frozen, schema-qualified invoker functions. Runtime has no evidence write ACLs.
    for function, table, body in (
        (
            "guard_revision",
            "knowledge_revisions",
            """
        IF TG_OP='DELETE' OR (to_jsonb(NEW) - ARRAY['status','approved_hash','approved_by','approved_at','updated_at'])
          IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status','approved_hash','approved_by','approved_at','updated_at'])
        THEN RAISE EXCEPTION 'Immutable knowledge revision'; END IF;
        RETURN NEW;""",
        ),
        (
            "guard_chunk",
            "knowledge_chunks",
            """
        IF TG_OP='INSERT' THEN
          IF NEW.revision_id IS NOT NULL THEN
            DECLARE allowed integer; BEGIN
            EXECUTE format('SELECT 1 FROM %I.knowledge_revisions WHERE id=$1 AND status=''draft'' FOR SHARE', TG_TABLE_SCHEMA)
              INTO allowed USING NEW.revision_id;
            IF allowed IS NULL THEN
              RAISE EXCEPTION 'Revision must be draft to attach chunks';
            END IF; END;
          END IF;
          RETURN NEW;
        END IF;
        IF OLD.revision_id IS NOT NULL AND (TG_OP='DELETE' OR
          (NEW.content,NEW.document_id,NEW.revision_id,NEW.position) IS DISTINCT FROM
          (OLD.content,OLD.document_id,OLD.revision_id,OLD.position))
        THEN RAISE EXCEPTION 'Immutable revision chunk'; END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;""",
        ),
        (
            "guard_review_event",
            "knowledge_review_events",
            """
        RAISE EXCEPTION 'Immutable review event'; RETURN NULL;""",
        ),
    ):
        connection.execute(
            sql.SQL("""CREATE OR REPLACE FUNCTION {}() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS {}""").format(
                sql.Identifier(schema, function), sql.Literal("BEGIN " + body + " END")
            )
        )
        connection.execute(
            sql.SQL(
                "CREATE TRIGGER {} BEFORE {} ON {} FOR EACH ROW EXECUTE FUNCTION {}()"
            ).format(
                sql.Identifier(function),
                sql.SQL(
                    "INSERT OR UPDATE OR DELETE"
                    if table == "knowledge_chunks"
                    else "UPDATE OR DELETE"
                ),
                sql.Identifier(schema, table),
                sql.Identifier(schema, function),
            )
        )
        connection.execute(
            sql.SQL("REVOKE ALL ON FUNCTION {}() FROM PUBLIC").format(
                sql.Identifier(schema, function)
            )
        )

    body = sql.SQL("""BEGIN
      IF current_user = 'bristo_runtime' THEN
        IF NEW.purpose = 'knowledge' THEN
          RAISE EXCEPTION 'Knowledge source is operator managed';
        END IF;
        IF TG_OP <> 'INSERT' THEN
          IF OLD.purpose = 'knowledge'
             OR EXISTS (SELECT 1 FROM {} d WHERE d.storage_id=OLD.id)
             OR EXISTS (SELECT 1 FROM {} r WHERE r.manifest->>'storage_id'=OLD.id::text)
          THEN RAISE EXCEPTION 'Knowledge source is operator managed'; END IF;
        END IF;
      END IF;
      IF TG_OP='DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END""").format(
        sql.Identifier(schema, "knowledge_documents"),
        sql.Identifier(schema, "knowledge_revisions"),
    )
    connection.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
        ).format(
            sql.Identifier(schema, "guard_knowledge_storage"),
            sql.Literal(body.as_string(connection)),
        )
    )
    connection.execute(
        sql.SQL(
            "CREATE TRIGGER guard_knowledge_storage BEFORE INSERT OR UPDATE OR DELETE ON {} FOR EACH ROW EXECUTE FUNCTION {}()"
        ).format(
            sql.Identifier(schema, "storage_objects"),
            sql.Identifier(schema, "guard_knowledge_storage"),
        )
    )
    connection.execute(
        sql.SQL("REVOKE ALL ON FUNCTION {}() FROM PUBLIC").format(
            sql.Identifier(schema, "guard_knowledge_storage")
        )
    )


def upgrade():
    def common():
        return [
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "is_test_data", sa.Boolean(), nullable=False, server_default="false"
            ),
        ]

    op.create_table(
        "knowledge_revisions",
        *common(),
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_documents.id"),
            nullable=False,
        ),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_hash", sa.String(64), nullable=False),
        sa.Column("approved_hash", sa.String(64)),
        sa.Column("approved_by", sa.Uuid(), sa.ForeignKey("staff_users.id")),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "in_review",
                "approved",
                "published",
                "superseded",
                "retired",
                name="revision_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True)),
        sa.Column("product_id", sa.Uuid(), sa.ForeignKey("products.id")),
        sa.Column("category_id", sa.Uuid(), sa.ForeignKey("product_categories.id")),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("market", sa.String(32), nullable=False),
        sa.Column("language", sa.String(20), nullable=False),
        sa.CheckConstraint(
            "valid_until IS NULL OR valid_until > valid_from", name="revision_dates"
        ),
        sa.CheckConstraint(
            "status NOT IN ('approved','published','superseded') OR (approved_hash = manifest_hash AND approved_hash IS NOT NULL AND approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="revision_approval",
        ),
    )
    op.create_index(
        "ix_knowledge_revisions_document_id", "knowledge_revisions", ["document_id"]
    )
    op.create_table(
        "knowledge_publications",
        *common(),
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_documents.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "revision_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_revisions.id"),
            nullable=False,
            unique=True,
        ),
    )
    op.create_table(
        "knowledge_review_events",
        *common(),
        sa.Column(
            "revision_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_revisions.id"),
            nullable=False,
        ),
        sa.Column(
            "actor_id", sa.Uuid(), sa.ForeignKey("staff_users.id"), nullable=False
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("manifest_hash", sa.String(64), nullable=False),
    )
    op.create_index(
        "ix_knowledge_review_events_revision_id",
        "knowledge_review_events",
        ["revision_id"],
    )
    op.add_column("knowledge_chunks", sa.Column("revision_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_knowledge_chunks_revision_id",
        "knowledge_chunks",
        "knowledge_revisions",
        ["revision_id"],
        ["id"],
    )
    op.create_index(
        "ix_knowledge_chunks_revision_id", "knowledge_chunks", ["revision_id"]
    )
    connection = op.get_bind()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    install_guards(connection.connection.driver_connection, schema)
    if connection.exec_driver_sql(
        "SELECT 1 FROM pg_roles WHERE rolname='bristo_runtime'"
    ).scalar():
        for table in (
            "knowledge_documents",
            "knowledge_chunks",
            "knowledge_revisions",
            "knowledge_publications",
            "knowledge_review_events",
        ):
            connection.exec_driver_sql(
                f'REVOKE ALL ON "{schema}"."{table}" FROM PUBLIC, bristo_runtime'
            )
            columns = (
                connection.execute(
                    sa.text(
                        "SELECT column_name FROM information_schema.columns WHERE table_schema=:schema AND table_name=:table"
                    ),
                    {"schema": schema, "table": table},
                )
                .scalars()
                .all()
            )
            for column in columns:
                connection.connection.driver_connection.execute(
                    sql.SQL(
                        "REVOKE INSERT ({}), UPDATE ({}), REFERENCES ({}) ON {} FROM PUBLIC, bristo_runtime"
                    ).format(
                        sql.Identifier(column),
                        sql.Identifier(column),
                        sql.Identifier(column),
                        sql.Identifier(schema, table),
                    )
                )
            connection.exec_driver_sql(
                f'GRANT SELECT ON "{schema}"."{table}" TO bristo_runtime'
            )


def downgrade():
    connection = op.get_bind()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    for function, table in (
        ("guard_revision", "knowledge_revisions"),
        ("guard_chunk", "knowledge_chunks"),
        ("guard_review_event", "knowledge_review_events"),
        ("guard_knowledge_storage", "storage_objects"),
    ):
        connection.exec_driver_sql(f'DROP TRIGGER "{function}" ON "{schema}"."{table}"')
        connection.exec_driver_sql(f'DROP FUNCTION "{schema}"."{function}"()')
    op.drop_index("ix_knowledge_chunks_revision_id", table_name="knowledge_chunks")
    op.drop_constraint(
        "fk_knowledge_chunks_revision_id", "knowledge_chunks", type_="foreignkey"
    )
    op.drop_column("knowledge_chunks", "revision_id")
    for table in (
        "knowledge_review_events",
        "knowledge_publications",
        "knowledge_revisions",
    ):
        op.drop_table(table)
