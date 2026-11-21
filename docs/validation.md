# Phase 2 validation - 2026-11-21

## Executed results

- Existing bristo-ai-dev-postgres-1 healthy on 127.0.0.1:5432; PostgreSQL 16 from existing container, pgvector 0.8.7 queried successfully.
- Incremental revision 7dfe858426b6 follows preserved 0001_vector. Upgrade applied to bristo_local and separate bristo_phase2_test. Current matches head; Alembic check reports no new operations. No database, volume or prior migration was deleted/reset.
- 21 domain tables plus alembic_version. FK, uniqueness, relationship persistence, product monetary constraints and message deduplication tested on PostgreSQL.
- Backend: 22 passed, no skips in full runner. First sandbox run had 19 passes and 2 temporary-directory permission errors; approved rerun passed, then added API lifecycle coverage passed. One Starlette/httpx deprecation warning remains. Ruff passed; pip check reports no broken requirements.
- Frontend: 4 tests passed; lint passed; TypeScript/Vite production build passed (29 modules). Mobile collapsible menu added with expanded-state and selection-close tests. All existing seven-item navigation tests preserved.
- Seeds executed twice on bristo_local: 3 customers, 3 channel identities, 3 conversations, 3 messages, 1 category, 1 product, 3 tickets and 1 draft knowledge metadata record. All is_test_data=true; names/content explicitly fictional; price is NULL. Test database also confirms seed idempotency.
- Private storage tested: invalid filename/content/type/size rejection, traversal prevention, owner-only reads/deletes, tombstone/physical deletion, HTTP authentication and API roundtrip. Storage object bytes never exposed through a static mount. Supabase remains unavailable/unconnected.
- Other running Docker projects were only listed, never changed. No live Bristo services, commit, push or deployment.

## npm audit diagnosis (release blocker)

Node v24.13.0; npm strict-ssl=true. HTTP_PROXY, HTTPS_PROXY and ALL_PROXY point to localhost. User .npmrc sets offline mode; no project .npmrc, NODE_EXTRA_CA_CERTS, SSL_CERT_FILE, REQUESTS_CA_BUNDLE or NPM_CONFIG_CAFILE was configured. Fresh audit explicitly overrides offline mode. Audit with --use-system-ca still fails: unable to verify the first certificate at the npm bulk-advisory endpoint. This establishes an unresolved trusted-chain problem along this registry/proxy path; the issuer/root cause was not conclusively identified. No certificate was installed and TLS verification was not disabled.

The previously reported 1 moderate and 2 critical vulnerabilities remain unverified. Current package names, paths, exploit applicability and compatible fixes cannot be established from the failed response. No force fix or major upgrade was attempted. Repair the approved CA chain, rerun npm audit --offline=false --json, then assess paths and apply compatible fixes with regression checks. Offline zero findings from earlier work are not a security clearance.

## Browser validation

No available browser automation tool. User reports prior desktop and 390px visual inspection. After the menu change, actual browser checks at 375, 390, 768, 1024 and 1440px remain manual; no screenshots or layout pass are claimed. Verify menu keyboard activation, visible focus, all seven destinations, no horizontal overflow and readable Sinhala/Tamil labels. Component tests do not substitute for layout testing.

## Production risks and next steps

High-priority release blockers: unresolved dependency vulnerability assessment and lack of production authentication/RBAC. Development routes are disabled by default and always disabled outside development, mitigating exposure only while that boundary is preserved. Shared development token is not staff identity.

Unverified/limited: file signature checks are not malware scanning; Windows ACLs need deployment verification; no immutable audit enforcement, automated orphan reconciliation, retention workflow, production backup/restore evidence or live cloud verification. These are documented future gates, not completed production protections. Do not use real customer data yet. Full security audit was not performed.

## Commands executed

- Read AGENTS.md, manifests, models/configuration, migrations, frontend and existing docs; inspected tree. Environment diagnostics printed only presence and proxy hostname, never credentials.
- docker compose -p bristo-ai-dev ps; docker ps --format names/ports/status (read-only).
- node --version; npm.cmd config get strict-ssl; npm.cmd config get cafile; npm.cmd audit --offline=false --json with NODE_OPTIONS=--use-system-ca.
- Existing backend .venv/Scripts/python.exe: -m alembic revision --autogenerate -m phase2_domain; -m alembic upgrade head; -m alembic current; -m alembic check.
- Python tests/run_postgres.py: guarded creation of bristo_phase2_test if missing, pytest -v -p no:cacheprovider with TEST_DATABASE_URL passed privately. Test fixture runs Alembic upgrade/check before integration tests.
- Python -m ruff check . --fix --no-cache; -m ruff format app/tests/migrations; final -m ruff check . --no-cache; -m pip check.
- Python -m app.services.seed (twice); SQLAlchemy read-only table/seed count, revision and vector queries.
- npm.cmd test; npm.cmd run lint; npm.cmd run build.

Phase 2 source and local automated validation are complete; audit and real-browser acceptance remain explicit blockers. Phase 3 was not started.
