# Database
Local PostgreSQL 16 includes pgvector. Migrations live in backend/migrations, the sole schema authority. No business records or seed data are created. Supabase migration connections will require an approved database URL and TLS; use a direct or session connection for migrations. The vector extension is preserved on downgrade to protect shared objects.
