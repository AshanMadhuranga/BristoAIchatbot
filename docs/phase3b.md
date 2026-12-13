# Phase 3B — secure WhatsApp outbound messaging

Implemented and locally verified on 2026-12-13. No real WhatsApp message was sent.
Existing Phase 3A changes remain on `feature/whatsapp-ai-integration`. No branch
change, commit, push, production deployment, Meta dashboard change, database reset
or Docker volume deletion occurred. AI orchestration remains out of scope.

## Result and architecture

The existing `Message` model stores outbound bodies, conversation links and provider
IDs. Two new tables provide durable dispatch and receipt metadata. The pre-existing
`IntegrationJob` has no payload, schedule, claim or uncertainty fields and remains
unchanged; it is not falsely treated as a working queue.

```mermaid
flowchart LR
  Operator[Local operator JSON stdin] --> Queue[Transactional enqueue + idempotency key]
  Queue --> DB[(PostgreSQL Message + WhatsAppOutbound)]
  Worker[Bounded worker invocation] --> Claim[FOR UPDATE SKIP LOCKED]
  Claim --> DB
  Claim --> Commit[Commit sending claim]
  Commit --> Meta[HTTPS Meta Graph API]
  Meta --> Result[Persist provider ID or retry/failure/uncertain]
  Result --> DB
  Webhook[HMAC-verified webhook] --> Inbox[(WhatsAppReceipt)]
  Inbox --> Reconcile[Match account + recipient + provider ID or callback UUID]
  Reconcile --> DB
```

- `WhatsAppOutbound`: one row per outbound Message; account-scoped unique operator
  idempotency key, recipient snapshot, state, attempt count, next availability,
  claim timestamp and sanitized error code. Same key/content returns the same job;
  reuse with different conversation/content is rejected. Queue writes are atomic.
- `WhatsAppReceipt`: minimal durable inbox with event fingerprint, account, provider
  ID, recipient, status, provider timestamp and optional Bristo callback UUID. Unknown
  provider IDs are retained so receipts arriving before send results can reconcile.
  No raw webhook, profile, error message or access token is stored in these tables.
- Worker commits `sending` before calling Meta. Concurrent workers cannot claim the
  same pending job. No database transaction is held during the HTTPS request.
  Claim-commit failure means no send. Result-commit failure leaves the durable claim;
  after five minutes it becomes `uncertain`, never automatically pending again.
- Worker scheduling uses PostgreSQL time, including enqueue defaults, claim age and
  backoff. Testing caught and fixed an initial comparison against the host clock.
- A normal success records the provider ID in `Message.external_id`, scoped by
  `whatsapp:<phone_number_id>`, and sets `sent`. Here `sent` initially means the API
  accepted the message; it is not proof of delivery. Signed statuses advance to
  `delivered`/`read`, or `failed`. Duplicate or out-of-order statuses never downgrade
  delivered/read. Delivery evidence can resolve uncertain or earlier failed states.
- Callback correlation requires the same configured account and recipient, a real
  job UUID with at least one attempt, and no conflicting existing provider ID.
  A callback UUID is correlation metadata, **not provider-side idempotency**.

## Retry policy and limitations

| Outcome | Durable action |
| --- | --- |
| HTTP 200 with valid provider message ID | `sent`; reconcile any earlier receipts |
| Connect timeout/connect error/pool timeout before transmission | Pending with bounded backoff |
| HTTP 429 or explicit rate codes 4, 80007, 130429, 131056 in a non-5xx rejection | Pending with backoff and bounded Retry-After support |
| Authentication/permission/recipient/policy/validation rejection | `failed`; no automatic retry |
| Read/write timeout, protocol failure, HTTP 408/5xx, unexpected redirect/success format, missing provider ID | `uncertain`; no automatic resend |
| Interrupted or stale sending claim | `uncertain`; await signed correlation or operator investigation |

At most five attempts for retryable rejection/connect failures. Backoff is
30 * 2^(attempt-1) seconds plus 0–10 seconds jitter, with the greater of that value
and a numeric Retry-After (capped at one day). HTTP-date Retry-After is not parsed.
No retries are hidden in the HTTP transport. TLS verification remains enabled;
redirects and environment-proxy inheritance are disabled. Connect timeout is five
seconds and read/write/pool timeout is fifteen seconds per operation.

Exactly-once delivery cannot be guaranteed across Meta and PostgreSQL. This design
prefers a held, potentially unsent message over a duplicate after an ambiguous
outcome. There is no automatic/manual-resend HTTP endpoint. Never create a new
idempotency key merely to bypass an uncertain job; investigate provider evidence
first. If Meta never returns an ID/callback, an uncertain job remains unresolved.
Provider-ID conflicts are also held as uncertain.

One invocation processes at most one eligible job and quarantines stale claims.
The durable queue works across restarts; a production scheduler/process supervisor,
alerts, queue UI, retention policy and high-volume performance validation are future
work. No Redis, Celery or distributed infrastructure was introduced or started.

This milestone supports individual phone-number recipients and text only, not
templates, groups, media, BSUID-only/username-only recipients or automatic replies.
Meta's current references describe BSUID-only users whose phone fields are omitted;
those remain unsupported by the Phase 3A identity/parser model. Use phone-number
test participants for the controlled trial. No local 24-hour window calculation is
claimed; have the test recipient initiate a conversation and let Meta enforce its
current free-form messaging rules. Window/policy rejection is terminal, not retried.

## Database security and migration

`bristo_runtime` now connects to local `bristo_local` using a newly generated random
password. It has LOGIN but no superuser, CREATEDB, CREATEROLE, replication, BYPASSRLS
or role memberships. Migration credentials retain the existing administrative role
in separate untracked `backend/.env.migrations`; application Settings do not load it.
Application `backend/.env` contains only the runtime DATABASE_URL for this connection.
The administrative credential itself was preserved, not rotated or printed.
Restart any previously running API/worker after provisioning: cached Settings and
SQLAlchemy pools in an older process do not automatically pick up the changed URL.
Fresh-process connections were verified; existing user-managed servers were not restarted.

`app.services.provision_runtime` is a guarded, idempotent setup command for the
existing local `bristo_local` and `bristo_phase2_test` databases. It refuses non-local
or non-development targets and unexpected elevated pre-existing runtime roles. It
does not silently rotate an existing runtime password. New role SQL uses a SCRAM
verifier rather than a plaintext password. Credentials are saved privately before
role creation commits, so later grant failure can be retried without losing them.

Grants are explicit, not blanket future-table permissions:

| Object | Runtime permissions |
| --- | --- |
| Approved database/schema | CONNECT / USAGE |
| customers, customer_channel_identities, conversations, messages, storage_objects, whatsapp_outbound, whatsapp_receipts | SELECT, INSERT, UPDATE |
| products, support_tickets, knowledge_documents | SELECT |
| audit_logs | INSERT and SELECT only on id/created_at/updated_at, required by ORM INSERT RETURNING |
| staff/role tables, migration version table, unrelated domain tables | No application grants |
| Sequences | None needed: application keys are UUIDs |

No DELETE, TRUNCATE, schema/table CREATE, ALTER, TEMP or role-management permissions
are granted. CREATE/TEMP database defaults and public-schema CREATE were revoked
from PUBLIC in the two Bristo databases so they cannot bypass the runtime boundary.
No business data was deleted. Re-run provisioning after migrations to grant only
the named tables; newly added unrelated tables do not automatically become accessible.

Migration **3d926027ee34**, following **7dfe858426b6**, adds the two tables, constraints
and indexes without changing existing rows. Applied to both local databases; head
matches model metadata with no drift. Downgrade would remove those new tables and
must not be used on accumulated message data without a separate approved plan.

From `backend`:

```powershell
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m app.services.provision_runtime
./.venv/Scripts/python.exe -m alembic current
./.venv/Scripts/python.exe -m alembic check
```

For first-time setup with the existing databases, privately put the administrative
URL in `.env.migrations` as `MIGRATION_DATABASE_URL=...`; set a local `DATABASE_URL`
in `.env`. The provisioner generates and saves a strong password if the runtime role
does not exist, replacing any copied template password. Never reuse a production
credential. Existing provisioned environments simply rerun the command without
changing their runtime password. The test runner deliberately loads migration
credentials for test setup, then passes the restricted URL separately for webhook
and outbound operation tests. Test fixture migration overrides are restored in a
finally block so an isolated test cannot migrate the application database by mistake.

## Configuration and operation

| Variable | Purpose |
| --- | --- |
| DATABASE_URL | Restricted application/worker connection |
| MIGRATION_DATABASE_URL | Tooling only; process environment or `.env.migrations`, not application Settings |
| WHATSAPP_VERIFY_TOKEN | GET challenge verification secret |
| META_APP_SECRET | POST raw-body HMAC verification secret |
| WHATSAPP_PHONE_NUMBER_ID | Approved receiving/sending phone-number ID |
| WHATSAPP_ACCESS_TOKEN | Server-side Bearer credential for sending; SecretStr |
| META_GRAPH_API_VERSION | Explicit supported version, format `vNN.0`; no implicit latest version |
| WHATSAPP_OUTBOUND_ENABLED | Defaults false; a deliberate send gate |
| WHATSAPP_TEST_RECIPIENTS | JSON list of approved recipient phone IDs; defaults empty |

Current local sending is **disabled**, with **zero allowlisted recipients**. No Meta
credentials were populated or regenerated. The receive endpoint still needs no
outbound token/version. No access token appears in a query string or log message.

There is no new manual-send web API because production staff authentication is not
implemented. Local operator access is through trusted OS/database access. To queue
a reviewed message later, pass JSON via stdin to `python -m app.services.queue_whatsapp`:

```json
{"conversation_id":"existing-whatsapp-conversation-uuid","body":"reviewed text","idempotency_key":"unique-logical-send-key"}
```

Recipient/account come from the stored conversation identity, not arbitrary HTTP
input. The recipient must be allowlisted at enqueue and again at send time. Queueing
does not itself make a network call. `python -m app.services.whatsapp_outbound`
performs one eligible dispatch only when the send gate is enabled. Do not run an
enabled worker with real credentials until the controlled test is explicitly approved.
Use the tests below for development; they cannot send to Meta because transport is mocked.

## Automated validation

Final backend: **81 passed, 0 failed, 0 skipped**. Frontend: **4 passed, 0 failed,
0 skipped**. One existing Starlette/httpx deprecation warning remains.

New coverage includes successful sends, provider/auth errors, rate limits,
connect/read/write/protocol failures, disabled/recipient gates, enqueue idempotency
and rollback, four concurrent enqueues, competing workers, bounded retry schedule,
claim/result commit failures, stale-claim uncertainty, early/unmatched statuses,
wrong-recipient callback rejection, duplicate/out-of-order statuses, status rollback,
restricted-role permission denials, restricted-role storage/audit compatibility and
verification-token response/log sanitization. Phase 3A regressions all remain passing.

All new provider responses use httpx MockTransport, including HTTP 200 results.
Real PostgreSQL is used for lifecycle/concurrency tests. Real loopback HTTP Phase 3A
tests still run. PostgreSQL schema provisioning uses administrative access; actual
webhook/outbox operations run as `bristo_runtime` in isolated generated test schemas.
Temporary schemas are removed after tests; final read-only queries found zero left
in either database. Existing application data and Docker volumes were preserved.

| Executed command/check | Result |
| --- | --- |
| Git status/branch and existing code/role inspection | Existing feature branch and Phase 3A work preserved; initial runtime was superuser |
| `python -m app.services.provision_runtime` (repeated) | Restricted role created, configuration split, grants applied idempotently; no credentials printed |
| Final inline Python `provision()` with private before/after URL comparison | Runtime credentials unchanged on repeat: true |
| `python -m alembic revision --autogenerate -m whatsapp_outbound` | Generated additive revision 3d926027ee34, inspected before applying |
| `python -m alembic upgrade head` | Applied locally; test runner applies/checks test DB |
| `python tests/run_postgres.py` initial expanded suite | 72 passed, 4 failed due to host/database scheduling-clock comparison |
| Same command after clock fix | 76 passed, 0 failed, 0 skipped |
| Same command after privacy/storage/concurrency additions | **81 passed, 0 failed, 0 skipped**, 64.82 seconds |
| `python -m pytest tests/test_whatsapp.py -q -p no:cacheprovider` final focused check | **24 passed**, 0 failed, 0 skipped; included within the full-suite coverage, not additional tests |
| `python -m ruff check app tests migrations --fix`; targeted `ruff format` | Import/style findings fixed; no dependency upgrade |
| `python -m ruff check .` final | Passed |
| `python -m alembic current`; `python -m alembic check` | New head and no drift |
| `python -m pip check` | No broken requirements |
| `npm.cmd test`; `npm.cmd run lint`; `npm.cmd run build` | Four tests, ESLint, TypeScript and Vite build passed |
| Read-only application/administrative SQL checks | Runtime is bristo_runtime; all five elevated role flags false; both DB revisions correct; outbound disabled and recipient list empty |
| `git check-ignore backend/.env backend/.env.migrations` | Both credential files ignored |
| `git diff --check` | Passed |

Python commands run from backend using `./.venv/Scripts/python.exe`; npm commands
from frontend. Tests were approved to run outside the sandbox for temporary files,
loopback sockets and esbuild processes. No live Graph API call was used for validation.

## Security review and remaining gates

This is a targeted implementation review, not a full security audit.

- **Resolved high finding:** application/worker superuser usage replaced with the
  restricted role; negative permission tests pass. Administrative secrets remain for
  tooling. Production must mount only the runtime credential into the app/worker and
  run migration tooling under a separate OS/service identity; same-user local files
  alone are not a security boundary against a compromised local user.
- **Mitigated medium finding:** verification query tokens are removed from ASGI scope
  before server response access logging; validation errors no longer echo token input.
  Upstream tunnel/proxy access logs are outside this middleware and still require
  query redaction. Keep `uvicorn ... --no-access-log` in the external test runbook.
- **Mitigated medium finding:** app SQLAlchemy engine hides bound parameters; provider
  errors store numeric/static codes rather than raw descriptions. PostgreSQL server
  error logs can still contain SQL/values; restrict access and configure retention/
  redaction before real participant data. Avoid HTTP wire/debug body/header logging.
- **Confirmed access boundary:** no unauthenticated sending endpoint was added.
  Local queue/worker commands require OS/config access and recipient allowlisting.
  Production staff authentication/RBAC is still missing and remains a production gate.
- **Unverified:** inherited Windows secret-file ACLs include workstation/tool identities;
  POSIX chmod is not proof of Windows ACL isolation. Both files are git-ignored.
  Dedicated deployment secret storage/service identities remain required.
- Historical dependency vulnerability assessment/trust-chain issue remains unresolved;
  no new security audit or TLS-verification bypass was attempted. httpx was already
  installed for tests and is now declared as a runtime dependency; no version upgrade.

## Controlled Meta test-number readiness

**Locally ready for an explicitly approved controlled test-number trial, not yet
verified with Meta and not production-ready.** No automated-test or migration blocker
remains. Before enabling sending:

1. Confirm the existing app's authorized token, `whatsapp_business_messaging` access,
   approved test phone-number ID and supported Graph version privately. Add only
   approved test recipient numbers and have them initiate the test conversation.
2. Approve an HTTPS webhook test route that preserves Bristo's current Google Apps
   Script callback and live number. Review proxy/tunnel logging and ensure development
   APIs stay disabled. No dashboard configuration is changed by this implementation.
3. Review the queued message and recipient, enable the gate only for the bounded
   trial, dispatch once, then verify provider-ID correlation and signed status receipt.
   Disable the send gate afterward. Do not automatically retry uncertain sends.
4. Record actual delivery evidence, permissions/window behavior and recovery results.
   Fix any external-integration discrepancy before broader traffic. Complete dependency,
   retention, monitoring, backup and staff-authentication gates before production.

Protocol sources reviewed: [Meta message API](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/message-api)
for the HTTPS endpoint/Bearer interface and [Meta status reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages/status)
for sent/delivered/read/failed events and optional callback data. API version 23 in
unit fixtures is synthetic test input, not a recommendation for deployment.

## Changed files for this phase

Created:

- `backend/app/core/migrations.py`, `backend/app/core/webhook_privacy.py`
- `backend/app/integrations/whatsapp_cloud.py`
- `backend/app/services/provision_runtime.py`, `queue_whatsapp.py`, `whatsapp_outbound.py`
- `backend/migrations/versions/3d926027ee34_whatsapp_outbound.py`
- `backend/tests/test_whatsapp_outbound.py`
- `docs/phase3b.md`

Modified existing/Phase 3A work:

- `backend/app/core/config.py`, `database.py`, `backend/app/main.py`
- `backend/app/models/domain.py`, `backend/migrations/env.py`, `backend/pyproject.toml`
- `backend/app/api/whatsapp.py`, `backend/app/integrations/whatsapp.py`, `backend/app/services/whatsapp.py`
- `backend/tests/run_postgres.py`, `test_phase2.py`, `test_whatsapp.py`, `test_whatsapp_postgres.py`
- `backend/.env.example`, `README.md`, `docs/architecture.md`, `docs/phase3a.md`

Private local changes: runtime URL in `backend/.env`; separate
`backend/.env.migrations`; PostgreSQL runtime role/grants and additive tables in the
two local databases. No secret values belong in this report or source control.
