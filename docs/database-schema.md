# Phase 2 database schema

All 21 domain tables use UUID primary keys, timezone-aware created_at/updated_at timestamps and is_test_data. PostgreSQL stores timestamptz instants consistently; display them with SET TIME ZONE 'UTC'. updated_at is maintained on SQLAlchemy updates; direct SQL maintenance must explicitly update it.

| Area | Tables and relationships |
|---|---|
| Staff | staff_users, staff_roles, staff_role_assignments; unique email/auth subject and unique user-role pair |
| Customers | customers -> customer_channel_identities -> conversations -> messages |
| Catalog | product_categories -> products -> product_images -> storage_objects |
| Knowledge | knowledge_documents -> knowledge_chunks; optional storage object and staff approver |
| Support | conversations -> support_tickets -> ticket_assignments; ticket_attachments links private storage |
| Sales | conversations -> sales_inquiries; customers -> orders -> order_items -> products |
| Operations | audit_logs, integration_jobs |

Identity uniqueness is (channel, account_id, external_id). No matching or merging by unverified name/phone occurs. External message uniqueness is (provider_scope, external_id), across conversations; future provider adapters must construct scope from channel plus business account. Null external IDs are allowed for internal/local messages. Job idempotency keys and order references are unique.

Foreign keys restrict deletion by default. FK lookup indexes and conversation/time message index support queries. Database CHECK constraints enforce enums, nonnegative prices, positive quantities, approval attribution and provisional-only orders. Monetary values use NUMERIC(12,2), never floats. ProductInput validates decimal precision and currency syntax. No prices, warranties or refund policies are seeded. Orders cannot become authoritative or paid in this phase.

Service transition rules exist for conversation, ticket, inquiry, order and integration-job statuses. Approval workflow and full staff authentication are deferred. Protected verification endpoints expose only identifiers and test flags, not public customer datasets. There is no general CRUD endpoint.

Migration chain: 0001_vector -> 7dfe858426b6. The second migration contains explicit table/index operations independent of runtime model imports. No migration history or existing records were removed. The separate bristo_phase2_test database validates upgrades and constraints; it is retained for inspection. Do not run downgrade on populated business databases without reviewed backup/restore planning.

Embeddings and model dimensions are deliberately deferred until the approved RAG design. pgvector remains enabled; knowledge chunks currently store text only.
