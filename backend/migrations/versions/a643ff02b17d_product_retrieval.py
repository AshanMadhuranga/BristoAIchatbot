"""Approved product variants and knowledge applicability."""

import sqlalchemy as sa
from alembic import op
from psycopg import sql

revision = "a643ff02b17d"
down_revision = "f420a9b713ce"
branch_labels = None
depends_on = None
RUNTIME_ROLE = "bristo_runtime"


def install_guards(connection, schema):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
        OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname IN ('product_variants','product_aliases') AND c.relowner=r.oid)
        FROM pg_roles r WHERE rolname=%s""",
        (schema, RUNTIME_ROLE),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for product catalogue")

    for function, table, body in (
        (
            "guard_variant",
            "product_variants",
            """
        PERFORM pg_advisory_xact_lock(hashtextextended('bristo:variant:' || OLD.id::text, 0));
        IF OLD.status='archived' AND TG_OP='UPDATE' AND NEW.status <> 'archived'
        THEN RAISE EXCEPTION 'Archived variant cannot be revived'; END IF;
        IF OLD.approved_hash IS NOT NULL AND (TG_OP='DELETE' OR
          (to_jsonb(NEW)-ARRAY['status','conflicted','updated_at']) IS DISTINCT FROM
          (to_jsonb(OLD)-ARRAY['status','conflicted','updated_at']))
        THEN RAISE EXCEPTION 'Approved variant is immutable'; END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;""",
        ),
        (
            "guard_product_alias",
            "product_aliases",
            """
        IF TG_OP <> 'INSERT' THEN
          EXECUTE format('SELECT approved_hash FROM %I.product_variants WHERE id=$1 FOR SHARE',TG_TABLE_SCHEMA) INTO approved USING OLD.variant_id;
          IF approved IS NOT NULL THEN RAISE EXCEPTION 'Approved aliases are immutable'; END IF;
        END IF;
        IF TG_OP <> 'DELETE' THEN
          EXECUTE format('SELECT approved_hash FROM %I.product_variants WHERE id=$1 FOR SHARE',TG_TABLE_SCHEMA) INTO approved USING NEW.variant_id;
          IF approved IS NOT NULL THEN RAISE EXCEPTION 'Approved aliases are immutable'; END IF;
          RETURN NEW;
        END IF; RETURN OLD;""",
        ),
    ):
        connection.execute(
            sql.SQL(
                "CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS {}"
            ).format(
                sql.Identifier(schema, function),
                sql.Literal("DECLARE approved text; BEGIN " + body + " END"),
            )
        )
        connection.execute(
            sql.SQL(
                "CREATE TRIGGER {} BEFORE {} ON {} FOR EACH ROW EXECUTE FUNCTION {}()"
            ).format(
                sql.Identifier(function),
                sql.SQL(
                    "INSERT OR UPDATE OR DELETE"
                    if table == "product_aliases"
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
    secure_catalogue(connection, schema)


def secure_catalogue(connection, schema):
    """Frozen ACL cleanup, including PUBLIC/default and leftover column grants."""
    present = connection.execute(
        "SELECT 1 FROM pg_roles WHERE rolname=%s", (RUNTIME_ROLE,)
    ).fetchone()
    principals = [sql.SQL("PUBLIC")]
    if present:
        principals.append(sql.Identifier(RUNTIME_ROLE))
    for table in ("product_variants", "product_aliases"):
        target = sql.Identifier(schema, table)
        columns = connection.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped",
            (f'"{schema}"."{table}"',),
        ).fetchall()
        for principal in principals:
            connection.execute(
                sql.SQL("REVOKE ALL ON {} FROM {}").format(target, principal)
            )
            for (column,) in columns:
                connection.execute(
                    sql.SQL(
                        "REVOKE INSERT ({}), UPDATE ({}), REFERENCES ({}) ON {} FROM {}"
                    ).format(
                        sql.Identifier(column),
                        sql.Identifier(column),
                        sql.Identifier(column),
                        target,
                        principal,
                    )
                )
        if present:
            connection.execute(
                sql.SQL("GRANT SELECT ON {} TO {}").format(
                    target, sql.Identifier(RUNTIME_ROLE)
                )
            )


def upgrade():
    def columns():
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
        "product_variants",
        *columns(),
        sa.Column(
            "product_id", sa.Uuid(), sa.ForeignKey("products.id"), nullable=False
        ),
        sa.Column("sku", sa.String(80), nullable=False, unique=True),
        sa.Column("market", sa.String(32), nullable=False),
        sa.Column("size_cm", sa.Numeric(6, 2), nullable=False),
        sa.Column("coating", sa.String(80), nullable=False),
        sa.Column("attributes", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "approved",
                "archived",
                name="variant_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("conflicted", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("approved_hash", sa.String(64)),
        sa.Column("approved_by", sa.Uuid(), sa.ForeignKey("staff_users.id")),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("size_cm > 0", name="variant_size_positive"),
        sa.CheckConstraint(
            "status != 'approved' OR (approved_hash IS NOT NULL AND approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="variant_approval_required",
        ),
    )
    op.create_index(
        "ix_product_variants_product_id", "product_variants", ["product_id"]
    )
    op.create_index("ix_product_variants_market", "product_variants", ["market"])
    op.create_table(
        "product_aliases",
        *columns(),
        sa.Column(
            "variant_id",
            sa.Uuid(),
            sa.ForeignKey("product_variants.id"),
            nullable=False,
        ),
        sa.Column("normalized", sa.String(200), nullable=False),
        sa.UniqueConstraint("variant_id", "normalized"),
    )
    op.create_index("ix_product_aliases_variant_id", "product_aliases", ["variant_id"])
    op.create_index("ix_product_aliases_normalized", "product_aliases", ["normalized"])
    op.add_column("knowledge_revisions", sa.Column("variant_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_knowledge_revision_variant",
        "knowledge_revisions",
        "product_variants",
        ["variant_id"],
        ["id"],
    )
    op.create_index(
        "ix_knowledge_revisions_variant_id", "knowledge_revisions", ["variant_id"]
    )
    connection = op.get_bind()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    install_guards(connection.connection.driver_connection, schema)


def downgrade():
    connection = op.get_bind()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    # Block publication writers while checking and dropping applicability. Retain
    # the order used by lifecycle operations: revision rows before publications.
    connection.exec_driver_sql(
        "LOCK TABLE knowledge_revisions IN ACCESS EXCLUSIVE MODE"
    )
    connection.exec_driver_sql(
        "LOCK TABLE knowledge_publications IN ACCESS EXCLUSIVE MODE"
    )
    if connection.exec_driver_sql(
        """SELECT EXISTS (SELECT 1 FROM knowledge_revisions r
        WHERE r.variant_id IS NOT NULL AND (r.status='published' OR EXISTS
          (SELECT 1 FROM knowledge_publications p WHERE p.revision_id=r.id)))"""
    ).scalar():
        raise RuntimeError(
            "Withdraw active variant publications before catalogue downgrade"
        )
    op.drop_index("ix_knowledge_revisions_variant_id", table_name="knowledge_revisions")
    op.drop_constraint(
        "fk_knowledge_revision_variant", "knowledge_revisions", type_="foreignkey"
    )
    op.drop_column("knowledge_revisions", "variant_id")
    for function, table in (
        ("guard_product_alias", "product_aliases"),
        ("guard_variant", "product_variants"),
    ):
        connection.exec_driver_sql(f'DROP TRIGGER "{function}" ON "{schema}"."{table}"')
        connection.exec_driver_sql(f'DROP FUNCTION "{schema}"."{function}"()')
        op.drop_table(table)
