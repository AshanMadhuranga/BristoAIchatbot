"""Fail-closed validation for evidence runtime privileges."""


def validate_runtime(connection, schema, role="bristo_runtime"):
    unsafe = connection.execute(
        """SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
        OR has_parameter_privilege(r.oid,'session_replication_role','SET')
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
        OR EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname=%s AND p.proname IN ('guard_discovery','guard_processing_format','guard_processing_source','discovery_state_valid','discovery_json_matches') AND p.proowner=r.oid)
        OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname=%s AND c.relname IN
           ('knowledge_documents','knowledge_chunks','knowledge_revisions',
            'knowledge_publications','knowledge_review_events','storage_objects','product_variants','product_aliases',
            'conversations','ai_processing','messages')
           AND c.relowner=r.oid)
        FROM pg_roles r WHERE rolname=%s""",
        (schema, schema, role),
    ).fetchone()
    if unsafe and unsafe[0]:
        raise RuntimeError("Unsafe runtime role for knowledge evidence")
