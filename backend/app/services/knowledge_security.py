"""Fail-closed validation for evidence runtime privileges."""


def validate_runtime(connection, schema, role="bristo_runtime"):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
        OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname=%s AND c.relname IN
           ('knowledge_documents','knowledge_chunks','knowledge_revisions',
            'knowledge_publications','knowledge_review_events','storage_objects','product_variants','product_aliases')
           AND c.relowner=r.oid)
        FROM pg_roles r WHERE rolname=%s""",
        (schema, role),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for knowledge evidence")
