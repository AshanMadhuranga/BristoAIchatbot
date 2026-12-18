Current knowledge publication and retrieval behavior is documented in [Milestone 4.2](knowledge-lifecycle.md). Legacy document approval alone no longer enables retrieval. Earlier validation records below describe their original revision.

# Architecture - Phase 2

The draft-only AI provider, retrieval and processing foundation is documented in
[Phase 4A](phase4a.md). It does not trigger outbound messaging.

Current messaging and runtime-role architecture is documented in
[Phase 3B](phase3b.md). The Phase 2 diagram below remains a foundation reference.

```mermaid
flowchart LR
  Browser[React staff shell] --> API[FastAPI]
  API --> Gate[Disabled-by-default development token gate]
  Gate --> Services[Domain and storage services]
  Services --> Repo[Repositories and SQLAlchemy]
  Repo --> DB[(PostgreSQL 16 + pgvector)]
  Services --> Local[Private local storage]
  Services -. future .-> Cloud[Bristo-owned Supabase private storage]
```

Controllers validate HTTP input, enforce access and delegate. Repositories provide bounded database access. Services enforce transitions and file lifecycle rules. SQLAlchemy models and explicit Alembic revisions define relationships and constraints. No customer identity auto-merging or live messaging occurs. The frontend remains a placeholder shell; its mobile menu is collapsible and keyboard accessible.

Public endpoint: GET /api/v1/health (liveness). All /api/v1/dev routes fail closed unless APP_ENV=development, DEV_API_ENABLED=true and DEV_API_TOKEN has at least 32 characters. Every call must send Authorization: Bearer <token>. Shared operator identity is strictly for local test data. Production mode disables these routes even with a valid token. No full staff sign-in, RAG or chatbot is implemented.

Database/storage errors return generic responses without serializing SQL parameters, credentials or file paths. CORS remains restricted to the existing development frontend. No request body/token logging is introduced. Run local API on loopback only.

Cloud deployment remains a future requirement: Docker-containerized backend on cloud hosting, browser-based staff access, Bristo-owned Supabase PostgreSQL and private Storage, TLS, least-privilege application and migration roles, monitored job processing, backups and restore drills. Migrate via reviewed Alembic upgrades and verified data/object checksum transfer, then staged cutover with rollback. Production requires real authentication/RBAC, audit immutability, retention rules, scanning and monitoring; development credentials and fixtures must not migrate.

Technical handover must include architecture/schema ownership, deployment/runbooks, credential rotation, backup restore evidence, alerts and escalation contacts, dependency maintenance cadence and Bristo-owned accounts. None of these future services has been connected or deployed.
