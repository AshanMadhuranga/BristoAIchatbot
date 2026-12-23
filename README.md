# Bristo AI

Milestone 4.5A offline preparation:
[isolated evaluation environment and fictional knowledge](docs/m45a-evaluation-environment.md).

Milestone 4.5B offline simulator:
[interactive fictional chat, scripted evaluation and reports](docs/m45b-chat-simulator.md).

Current Milestone 4.4 execution guidance and dated acceptance history:
[stabilization and guarded Windows validation](docs/m44-stabilization.md).

Phase 4A adds explicit multilingual AI draft processing, approved-only pgvector
retrieval, and offline provider tests. OpenAI access and WhatsApp sending remain
disabled. See [Phase 4A architecture, setup and verification](docs/phase4a.md).

Phase 3B adds a restricted database runtime role, durable WhatsApp outbox, mocked
Cloud API sender tests and delivery status reconciliation. Sending remains disabled.
See [Phase 3B setup, security and validation](docs/phase3b.md). Alembic now reads
`MIGRATION_DATABASE_URL` from private `backend/.env.migrations`; application
`DATABASE_URL` uses `bristo_runtime`. Existing Phase 1/2 setup below is historical;
use the Phase 3B provisioning instructions when configuring database credentials.

Phase 3A receive-only WhatsApp webhook is now implemented locally. See
[the assessment, validation results and safe test runbook](docs/phase3a.md).
PostgreSQL persistence/concurrency and synthetic HTTP verification pass. Live Meta
delivery remains outstanding; see the runbook's controlled-integration gates.

Phase 2 adds relational models, private local storage, guarded development APIs and fictional seeds. No completed chatbot, official data or connected external services. Dashboard modules remain development placeholders.

## Structure

- backend/: FastAPI, tests and Alembic migrations; app/api, core, models, services, repositories and integrations.
- frontend/: React, Vite, TypeScript and Tailwind shell.
- database/: database ownership and future hosting notes.
- docs/: architecture, Mermaid diagram, roadmap and validation results.
- scripts/check.ps1: local checks.
- compose.yaml: PostgreSQL 16 with pgvector.

## Windows PowerShell setup

Requirements: Python 3.12+, Node.js 22+, Docker Desktop with its Linux engine running. From the project root, first-time setup:

```powershell
Set-Location C:\Users\madhu\Music\Aichatbot
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path backend/.env)) { Copy-Item backend/.env.example backend/.env }
if (!(Test-Path frontend/.env)) { Copy-Item frontend/.env.example frontend/.env }
notepad .env
notepad backend/.env
```

Choose a local password and replace both password placeholders consistently. URL-encode special characters in DATABASE_URL. Never reuse production credentials. Do not overwrite existing .env files when repeating setup.

```powershell
docker compose -p bristo-ai-dev up -d --wait postgres
Set-Location backend
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e '.[dev]'
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m alembic current
./.venv/Scripts/python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

In another terminal:

```powershell
Set-Location C:\Users\madhu\Music\Aichatbot\frontend
npm.cmd install
npm.cmd run dev
```

Use npm.cmd ci for subsequent installs with the lockfile. The backend's validated dependency snapshot is requirements-dev.lock.txt when available; install it before the editable project for matching versions.

URLs: http://localhost:5173 (frontend), http://localhost:8000/api/v1/health (liveness), http://localhost:8000/docs (API documentation). PostgreSQL is localhost:5432. The backend runs without PostgreSQL for health checks. CORS allows http://localhost:5173; update CORS_ORIGINS if that origin changes.

## Checks

```powershell
Set-Location C:\Users\madhu\Music\Aichatbot
./scripts/check.ps1
# Individual commands if PowerShell script execution is restricted:
Set-Location backend
./.venv/Scripts/python.exe -m pytest
./.venv/Scripts/python.exe -m ruff check .
./.venv/Scripts/python.exe -m alembic upgrade head --sql
# Requires running PostgreSQL:
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m alembic check
Set-Location ../frontend
npm.cmd test
npm.cmd run lint
npm.cmd run build
```

Stop servers with Ctrl+C. From the root, docker compose -p bristo-ai-dev stop postgres stops PostgreSQL while retaining its volume. See docs/validation.md for actual results. Architecture and phased roadmap are in docs/. No commit, push or deployment is required.

Compose project: bristo-ai-dev; service: postgres; host: 127.0.0.1:5432; container port: 5432. Local environment files now exist; preserve them. Never prune unrelated Docker resources. See docs/validation.md for outstanding audit and manual-browser checks.

## Phase 2 development workflow

Existing local configuration and virtual environment should be preserved. Run from backend:

```powershell
Set-Location C:\Users\madhu\Music\Aichatbot\backend
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m alembic current
./.venv/Scripts/python.exe -m alembic check
./.venv/Scripts/python.exe -m app.services.seed
./.venv/Scripts/python.exe tests/run_postgres.py
./.venv/Scripts/python.exe -m ruff check .
./.venv/Scripts/python.exe -m pip check
```

The seed command requires development mode and local bristo_local/bristo_phase2_test, serializes reruns with an advisory lock, and inserts only missing deterministic fictional records. The test runner provisions only bristo_phase2_test on the existing local container; it never drops a database. Database integration tests are skipped by plain pytest unless TEST_DATABASE_URL is supplied; use the runner for full coverage.

Protected endpoints are disabled by default. To verify them locally, generate a strong random token privately (for example with Python secrets.token_urlsafe(32)), set DEV_API_ENABLED=true and DEV_API_TOKEN in backend/.env, then restart the backend. Do not paste the token into documentation, source or browser frontend configuration. Calls require Authorization: Bearer <token>. Production mode always disables these routes. This shared development operator is not real staff login.

- GET /api/v1/dev/records/{resource}: customers, conversations, products, tickets or knowledge; offset >=0 and limit 1..100. Returns IDs and test flags.
- POST /api/v1/dev/files?filename=test.txt&purpose=complaint: raw binary request body and allowlisted Content-Type. Purpose may be product_image, knowledge or complaint.
- GET /api/v1/dev/files/{UUID}: authorized private attachment download.
- DELETE /api/v1/dev/files/{UUID}: revoke access then delete physical content.

See docs/database-schema.md, docs/storage-architecture.md and docs/pgadmin-inspection.md. The existing virtual environment is Python 3.12.9. Supabase is not configured. Storage defaults to backend/data/private-storage; preserve its ACLs and never expose it through a static server.

Release blockers: a fresh npm audit remains blocked by the proxy certificate chain; do not disable strict-ssl. Current-width browser checks need manual verification at 375, 390, 768, 1024 and 1440 pixels after the menu change. Prior desktop/390px verification was reported by the user, not rerun by automation.
