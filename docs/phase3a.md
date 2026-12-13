# Phase 3A assessment and runbook — 2026-12-13

Phase 3B follow-up: the runtime-superuser finding below has been resolved locally,
and delivery statuses now persist/reconcile outbound messages. See
[Phase 3B](phase3b.md) for the new migration, restricted-role verification, updated
test totals and controlled-integration prerequisites. Historical Phase 3A results
remain below for traceability.

## Verification follow-up — current result

**50 backend tests passed, 0 failed, 0 skipped; 4 frontend tests passed, 0 failed,
0 skipped.** All 11 previously skipped PostgreSQL tests passed, followed by four
additional PostgreSQL webhook tests. This section supersedes the database blockers
in the initial-run history below. No database/webhook runtime defect was reproduced;
this follow-up changed test coverage and documentation only.

### Database connection, recovery and root-role investigation

- Actual application settings point to `127.0.0.1:5432/bristo_local`, username
  `bristo_local`. Username/password comparisons with root Compose environment
  configuration both returned true; passwords and complete URLs were not printed.
  A connection using the application's `get_engine()` reported current_user
  `bristo_local` and current_database `bristo_local`.
- Container `bristo-ai-dev-postgres-1`, service `postgres`, image
  `pgvector/pgvector:pg16`, is healthy, published only on `127.0.0.1:5432`.
  Server reports PostgreSQL **16.16**. Recovery completed and connections succeeded;
  no repair, reset or reinitialization was needed.
- Both `bristo_local` and `bristo_phase2_test` have pgvector **0.8.7** and revision
  **7dfe858426b6**. Local `alembic current` reports head and `alembic check` reports
  no new upgrade operations. The guarded test fixture also upgraded/checked the test
  database successfully. No new migration was created.
- The reported root-role failure occurred at **2026-12-13 13:15:00 Sri Lanka time**
  (07:45:00 UTC in the log). The actual container health-check command is
  `pg_isready -U $POSTGRES_USER -d $POSTGRES_DB`; its five inspected recent results
  all exited zero. Application configuration explicitly supplies `bristo_local`.
  Neither inspected configuration requests a root database role.
- The container's default shell user is root. An unqualified `psql` or `pg_isready`
  diagnostic could therefore request the OS username. PostgreSQL documents this
  [default username behavior](https://www.postgresql.org/docs/16/libpq-connect.html)
  and notes that [pg_isready can log failed authentication attempts while checking
  readiness](https://www.postgresql.org/docs/16/app-pg-isready.html).
  **Inference:** an unqualified diagnostic is the likely cause. The historical log
  lacks caller identity, so the exact initiating command is not proven. No root role
  was created. Specify `-U bristo_local -d bristo_local` for local diagnostics.

### Additional verification and isolation

Extended `backend/tests/test_whatsapp_postgres.py` with four tests:

1. Real Uvicorn loopback HTTP on an ephemeral port: GET challenge returns exact
   plain text; six simultaneous HMAC-signed POSTs deliver three distinct IDs twice.
   All six return 200. Independent database queries see exactly one customer, one
   channel identity, one open conversation and three committed messages.
2. Actual PostgreSQL division-by-zero failure after the second message has been
   flushed: response 503, zero customer/identity/conversation/message rows committed;
   retry and duplicate replay return 200 with exactly two messages.
3. Injected failure at the SQLAlchemy connection commit event: 503 and zero rows;
   removing the injected failure allows one committed message. This verifies the
   commit-error path, not ambiguous network failure after a server-side commit.
4. Hold the receiving-account advisory lock in another transaction: HTTP request
   times out with 503, writes nothing, then succeeds after release. Existing tests
   also verify direct PostgreSQL deduplication and competing-worker lock retry.

Tests use synthetic credentials/payloads and per-test randomly named schemas only
inside guarded `bristo_phase2_test`. Real receiver, parser, persistence and locking
code run against PostgreSQL; only the engine destination and explicit fault injection
are substituted. Tables in these temporary schemas use the current model metadata;
the existing schema test independently verifies Alembic and database constraints.
Each test removes only its generated schema. Final read-only queries found **zero
remaining `webhook_test_` schemas** in either database. Existing business/development
tables and rows were not reset. The earlier seed-idempotency test ran in the existing
test database using its established fictional seed routine.

The test HTTP server was stopped. No tunnel, external request, customer message,
Meta callback change, credential regeneration, role change, commit, push, branch
change, volume deletion or deployment occurred.

### Commands and exact results for this follow-up

Python below means `./.venv/Scripts/python.exe` from `backend`; npm commands ran
from `frontend`, Docker/Git from the repository root.

| Command/check | Result |
| --- | --- |
| `git status --short`; `git branch --show-current` | Preserved existing Phase 3A changes on `feature/whatsapp-ai-integration` |
| `docker compose ps`; `docker compose logs --tail 100 postgres` | Initial sandbox access denied; approved rerun confirmed healthy container, completed recovery and single reported root-role log entry |
| `docker inspect --format '{{json .Config.Healthcheck.Test}} {{json .Config.User}} {{json .State.Health}}' bristo-ai-dev-postgres-1` | Explicit configured-user health check; five recent successful checks |
| Container shell `id -un` diagnostic | root OS user; no database root role requested or created |
| Inline Python using dotenv, `make_url`, `get_engine`, SQLAlchemy read-only queries | Credentials match Compose; current user/database, server/vector versions, revision and role attributes verified without exposing secrets |
| `python -m alembic current`; `python -m alembic check` | Head `7dfe858426b6`; no drift |
| `python tests/run_postgres.py` before added coverage | **46 passed, 0 failed, 0 skipped**, 1 existing deprecation warning; all 11 formerly skipped tests ran |
| `python -m ruff check tests/test_whatsapp_postgres.py --fix`; `python -m ruff format tests/test_whatsapp_postgres.py` | One import-order issue fixed; test formatting applied |
| `python tests/run_postgres.py` final | **50 passed, 0 failed, 0 skipped**, 1 existing Starlette/httpx deprecation warning, 21.34 seconds |
| `python -m ruff check .` | Passed |
| `python -m pip check` | No broken requirements |
| `npm.cmd test` | **4 passed, 0 failed, 0 skipped** |
| `npm.cmd run lint`; `npm.cmd run build` | Passed ESLint, TypeScript and Vite production build |
| Read-only version/revision/schema queries against both databases | Both at expected revision/vector version; zero leftover generated schemas |
| `git diff --check` | Passed |

### Security and controlled Meta test-number readiness

**Receiver functionality is ready for a controlled integration trial once the
following setup/security gates are met. It is not yet verified end to end with Meta
or approved for production.** No PostgreSQL/test-suite blocker remains.

- **Confirmed high risk before external exposure:** `bristo_local` has `rolsuper=true`
  and `rolcreatedb=true`, and the local app uses that role. A backend compromise would
  have cluster-wide database privileges. Use a separate least-privilege runtime role
  and isolated test database for external test-number traffic; retain the migration/
  provisioning role separately. Privileges were inspected, not changed.
- Confirmed medium logging concern remains: verification URLs contain tokens, and
  PostgreSQL error logging can include statements/values (observed in synthetic
  constraint-test logs). Configure query/body/parameter redaction and restricted log
  retention before using any real participant data. The loopback server disabled
  access logs and the application returns generic database errors.
- Obtain administrator approval for a test-number routing plan that preserves the
  existing Google Apps Script production callback. Configure the existing app secret,
  approved test phone ID and verification token privately. Validate an HTTPS endpoint
  and Meta's actual signed delivery/retry behavior; none of those external checks ran.
- Keep development APIs disabled and test participants/data controlled. Existing
  production staff-authentication, dependency-audit trust-chain and retention/backup
  limitations remain; this was targeted verification, not a full security audit.

Highest-value next steps: separate runtime database privileges, review HTTPS/logging
settings, then perform an administrator-approved test-number trial with a rollback
plan. The future milestone plan below remains a proposal, not authorization.

## Repository assessment

Work began on `feature/whatsapp-ai-integration` with a clean working tree. No branch,
commit, push, deployment, live integration or production-data change was performed.

The backend uses FastAPI routers, synchronous SQLAlchemy sessions, services and a
generic repository. `app/main.py` registers health and guarded development APIs and
sanitizes database/storage exceptions. `core/access.py` provides a shared local
operator token only, not staff authentication. Private file storage validates type,
size and filenames and checks ownership. Customer identity is scoped by channel,
receiving account and sender; message uniqueness is provider scope plus external ID.

Detected installed backend versions: Python 3.12 environment, FastAPI 0.165.0,
SQLAlchemy 2.1.9, Alembic 1.20.1, psycopg 3.3.9, Pydantic 2.14.4,
pydantic-settings 2.16.3, pytest 9.2.0, Ruff 0.17.6, httpx 0.28.1.
Frontend: React 19.3.1, Vite 6.4.6, TypeScript 5.7.3, Tailwind 4.3.5,
Vitest 3.2.7, ESLint 9.39.5. No dependencies were changed.
Compose specifies `pgvector/pgvector:pg16`; the follow-up verified PostgreSQL 16.16
and pgvector 0.8.7 after Docker Desktop became available.

| Capability | Classification and reusable code |
| --- | --- |
| Health, CORS, guarded development access | Implemented and verified by local tests; `api/health.py`, `core/access.py` |
| Domain input/transition validation, file validation | Implemented and verified by available tests; `services/domain.py`, `services/storage.py` |
| PostgreSQL schema and relationships | Implemented and verified in follow-up; `models/domain.py`, migrations `0001_vector` and `7dfe858426b6` |
| Customers, channel identities, conversations, messages | Reused by receiver; SQLite and PostgreSQL persistence, concurrency and rollback verified |
| Tickets and assignments, sales inquiries, provisional orders | Partially implemented models/transitions; no operational workflows |
| Products and knowledge | Partially implemented metadata, private files and approval constraints; no approved business content or retrieval engine |
| Staff roles and audit logs | Partially implemented tables; no production identity/RBAC or immutable audit enforcement |
| Integration jobs | Partially implemented lifecycle metadata; lacks payload/worker/lease, so not a durable queue |
| Frontend | Verified shell with seven placeholder destinations and four tests; no API client, login or working shared inbox |
| WhatsApp receive | Phase 3A implementation below; automated synthetic tests verified; live delivery blocked by approved setup/access |
| WhatsApp send, AI, RAG, language detection, external stock/orders | Missing |
| Messenger, website chat, analytics, production monitoring | Missing |
| Deployment | Partial local Compose and check script; no tracked CI workflow or backend deployment image |

## Changes

Created `backend/app/api/whatsapp.py`, `integrations/whatsapp.py`,
`repositories/whatsapp.py`, `services/whatsapp.py`, `tests/test_whatsapp.py`,
`tests/test_whatsapp_postgres.py`, and this report. Modified
`backend/app/core/config.py`, `backend/app/main.py`, `backend/.env.example`, and README.
No models or migrations changed. Frontend unchanged.

- GET `/api/v1/webhooks/whatsapp`: subscription mode and constant-time verification
  token check; plain-text challenge, no-store response; invalid token/mode 403,
  missing parameters 422, unconfigured token 503.
- POST same path: streamed 1 MiB limit, raw-byte HMAC-SHA256 check before parsing,
  typed bounded payload validation, configured receiving-number allowlist. Invalid
  signatures/account 403, invalid payload 400, oversized body 413, missing setup 503.
- Text persists in the existing message body. Unsupported types persist a labeled
  placeholder under the same message ID; media is not fetched. Status notifications
  are validated and acknowledged without creating customer messages or updating
  delivery state (outbound lifecycle is Phase 3B).
- All batch writes commit in one transaction before 200. Failures roll back and
  return sanitized 503 through the existing exception handler. Retried successful
  messages are deduplicated by `whatsapp:<phone_number_id>` and WhatsApp message ID.
- Reuse channel identity and earliest open conversation. A closed conversation
  causes a new open one only for a new message; an old duplicate creates nothing.
  Profiles are not copied, identities are not merged across channels, and `verified`
  stays false because a signed webhook is not a separate identity-verification flow.
- PostgreSQL transaction advisory locks serialize each receiving account across
  workers before identity lookup, with a 2-second lock timeout and 3-second statement
  timeout. Existing uniqueness constraints remain a backstop. Other future writers
  must follow the same lock protocol; no global one-open-conversation constraint is
  claimed. Account-level serialization is intentionally conservative for this phase.
- Processing runs in a threadpool with its own session. No volatile background
  task acknowledges work before persistence. No queue is needed for this short
  receive-only path; add a durable inbox/outbox before AI or external API work.

Limits: timestamps are validated but not persisted separately; created_at is receipt
time. Unsupported media content is intentionally discarded. Only the `messages`
subscription field is supported. This is a single configured receiving-number
integration. Normal latency and high-load behavior have not been measured.

## Initial implementation validation history

Backend commands ran from `backend`, frontend commands from `frontend`, Docker/Git
commands from the repository root. Python refers to `./.venv/Scripts/python.exe`.

| Command | Result |
| --- | --- |
| `git status --short`; `git branch --show-current`; `rg --files` | Clean starting tree, existing feature branch, inventory inspected |
| `python tests/run_postgres.py` | Waited without output; interrupted after Docker engine was confirmed unavailable; no integration success claimed |
| `python -m pytest -q -p no:cacheprovider` baseline | Sandbox: 12 passed, 9 skipped, 1 temporary-directory permission error; approved rerun: 13 passed, 9 skipped |
| `python -m ruff check .` baseline | Passed |
| `npm.cmd test`; `npm.cmd run lint`; `npm.cmd run build` | Sandbox test/build blocked by esbuild spawn EPERM; lint passed. Approved test/build rerun: 4 tests passed and TypeScript/Vite build passed |
| `docker compose config --quiet` | Passed without printing resolved credentials |
| `docker compose ps` | Docker Linux engine pipe absent; database unavailable |
| `python -m pip list`; `npm.cmd ls --depth=0` | Installed dependency versions inspected |
| `python -m pytest tests/test_whatsapp.py -q -p no:cacheprovider` | 22 new tests passed |
| `python -m pytest -q -p no:cacheprovider` after changes, approved execution | 35 passed, 11 skipped; PostgreSQL tests skipped, including two new database-specific tests |
| `python -m alembic upgrade head --sql` | Offline migration SQL generation passed; no database modified |
| `python -m pip check` | No broken requirements |
| `python -m ruff check .` final | Passed after fixing import/style findings in the new PostgreSQL tests |
| `python -m pytest tests/test_whatsapp.py tests/test_whatsapp_postgres.py -q -p no:cacheprovider` final | 22 passed, 2 PostgreSQL tests skipped |
| `git diff --check` final | Passed |

At the initial implementation stage, one Starlette/httpx deprecation warning remained. No configured backend type
checker was found. Frontend build includes `tsc --noEmit`. At that stage no live Alembic drift check,
PostgreSQL locking test, real Meta call, tunnel, browser check, dependency security
audit or performance test passed in this session. The previous audit certificate-chain
blocker remains unverified; a fresh vulnerability audit was not attempted.

## Configuration and safe local testing

Privately configure in `backend/.env`:

- `WHATSAPP_VERIFY_TOKEN`: a new strong local verification secret; unrelated to an
  outbound API token. Do not print or commit it.
- `META_APP_SECRET`: existing app secret for real Meta requests. Use a synthetic
  local secret for synthetic tests; no credential regeneration is necessary.
- `WHATSAPP_PHONE_NUMBER_ID`: receiving phone-number ID, not the telephone number,
  app ID or WABA ID. Synthetic fixtures use `2000`.
- Existing `DATABASE_URL`: a migrated, isolated development database. Set an
  appropriate connection timeout, e.g. `?connect_timeout=5` for psycopg.

No `WHATSAPP_ACCESS_TOKEN` or `META_GRAPH_API_VERSION` is required or added for this
receiver. App ID `2393119501492738` identifies the existing app but is not a receiver
configuration value. The WABA ID appears in entry.id; this implementation authorizes
the signed payload by receiving phone ID rather than a separate WABA allowlist.

Run the synthetic TestClient suite above: it uses fake identities, a local secret,
and isolated in-memory tables and never calls Meta. It covers GET verification,
missing/invalid signatures, raw body signing, multilingual text, duplicates, reuse,
statuses, unsupported messages, malformed data, wrong number, size limit, write
rollback, commit rollback and retry. For PostgreSQL validation, start the existing
approved local Docker environment, then run `python tests/run_postgres.py`; its
guarded fixture migrates/checks only `bristo_phase2_test`. Do not reset volumes.

For an HTTP smoke test, use a separate synthetic-data database and local synthetic
credentials. Start from backend with:

```powershell
./.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Use the `payload()` and `signed()` examples in `tests/test_whatsapp.py` to build a
fictional JSON body, sign its exact UTF-8 bytes using HMAC-SHA256, and POST it with
`X-Hub-Signature-256: sha256=<hex>`. For a network client, replace the TestClient
with an httpx client whose base_url is `http://127.0.0.1:8000`. Repeat the same ID
and inspect the database to confirm one message. Verification uses `hub.mode`,
`hub.verify_token`, and `hub.challenge` query parameters; avoid logging the URL.

An HTTPS tunnel can expose local port 8000 using an approved tunnel tool, for example
`ngrok http 8000`; the callback path is `/api/v1/webhooks/whatsapp`. Review tunnel
request retention/inspection settings and disable body/query logging. Keep the
development API disabled. No tunnel was installed or started here.

Test the tunnel with the same synthetic signed HTTP requests. This tests transport
and receiver behavior without changing Meta's existing Google Apps Script callback.
It does NOT prove Meta-to-backend delivery. Do not save the tunnel URL in the live
Meta app. Any actual Meta callback/subscription change requires administrator
approval and a reviewed test route/cutover/rollback plan. Do not create another app
or WABA, migrate/register the real number, or message customers for this phase.
Meta setup labels and assigned permissions remain externally unverified.

Official protocol references:
[Meta webhook verification and signatures](https://developers.facebook.com/docs/graph-api/webhooks/getting-started)
and [Meta's WhatsApp webhook interface](https://whatsapp.github.io/WhatsApp-Nodejs-SDK/api-reference/webhooks/start/).

## Security findings and blockers

This was a targeted implementation review, not a full security audit.

- Confirmed, high deployment blocker: production staff authentication/RBAC is absent.
  Existing local token access is deliberately disabled outside development. Implement
  real staff identity and authorization before exposing staff/customer workflows.
- Confirmed, medium operational risk: default HTTP access logs may include GET
  verification tokens in query strings. Use the no-access-log command above and
  redact query strings in proxy/tunnel logs before external testing. The receiver
  does not log payloads, signatures or secrets.
- Potential, severity unverified: historical dependency findings in `docs/validation.md`
  have not been reassessed. Repair the approved CA trust path and run fresh dependency
  audits; do not treat `pip check` or an offline audit as security clearance.
- Unverified production controls: retention, encrypted backups, malware scanning,
  immutable audits, Windows storage ACLs and restore testing. Keep synthetic data
  until those controls and the PostgreSQL/live-delivery gates are reviewed.

## Ordered follow-up plan (not authorization to implement)

1. Finish Phase 3A external preparation: PostgreSQL tests, migration drift and synthetic
   HTTP concurrency/retries now pass. Separate runtime database privileges, measure
   acknowledgement latency under expected load and review proxy logging/request limits.
   Obtain approval before live Meta testing.
2. Phase 3B: official Cloud API sender adapter, scoped credentials/version, durable
   outbox, retries, delivery-status persistence and approved recipient tests.
3. Phase 4: approved knowledge ingestion, multilingual evaluation, RAG citations,
   prompt-injection boundaries and safe handoff for uncertain answers.
4. Phase 5: authenticated CRM/catalog and read-only stock/order adapters first;
   review ownership and data mapping before enabling writes.
5. Phase 6: staff identity/RBAC, assignment/handoff lifecycle and shared inbox.
6. Phase 7: CI, dependency remediation, telemetry, alerts, retention, least-privilege
   database roles, deployment packaging, backups and restore drills.
7. Phase 8: administrator-approved controlled WhatsApp rollout, test recipients,
   monitoring, gradual traffic and a documented rollback to the existing webhook.
8. Phase 9: Messenger and website adapters reusing domain models and channel scoping.
