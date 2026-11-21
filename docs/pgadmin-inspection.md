# Inspect local PostgreSQL in pgAdmin 4

1. Open the installed pgAdmin 4 desktop application. No installation is performed by this project.
2. In Servers, choose Register > Server. General name: Bristo local development.
3. Connection host: 127.0.0.1; port: 5432; maintenance database: bristo_local.
4. Obtain POSTGRES_USER and POSTGRES_PASSWORD privately from the root .env file. Do not copy credentials into screenshots, tickets or source files. backend/.env contains the matching URL. Avoid saving the password on shared machines.
5. Save, expand Databases > bristo_local > Schemas > public > Tables. Refresh if necessary.
6. Right-click customers, products, conversations, messages, support_tickets or knowledge_documents > View/Edit Data > First 100 Rows. Inspect only; do not change data through the grid. All seeded rows are labeled FICTIONAL TEST and is_test_data=true.
7. Open Query Tool and use read-only queries below. The separate bristo_phase2_test database contains integration-test fixtures and is not the application database.

```sql
SET TIME ZONE 'UTC';
SELECT version();
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
SELECT version_num FROM alembic_version;
SELECT table_name FROM information_schema.tables
WHERE table_schema='public' ORDER BY table_name;
SELECT id, display_name, is_test_data FROM customers WHERE is_test_data;
SELECT sku, name, price, status FROM products WHERE is_test_data;
SELECT i.channel, c.id, c.status FROM conversations c
JOIN customer_channel_identities i ON i.id=c.identity_id WHERE c.is_test_data;
SELECT subject, status FROM support_tickets WHERE is_test_data;
SELECT title, status FROM knowledge_documents WHERE is_test_data;
```

Alembic stores the current head in alembic_version; complete revision history is in backend/migrations/versions and `python -m alembic history`. Expected head: 7dfe858426b6. Never reset volumes or modify other Docker projects to inspect this database.
