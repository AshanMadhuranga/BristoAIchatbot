# Milestone 4.5C — offline implementation and operator guide

This release implements the approved architecture **offline only**. It uses the
existing OpenAI adapter code with an explicit `httpx.MockTransport`; it has no
live-transport CLI, paid-approval switch or need for an API key. Setting
`paid_approved=true` is rejected. Model names remain configurable and unapproved.
Do not describe these mock responses, embeddings or costs as real AI measurements.

The accepted normal/mock behavior remains unchanged. The persistent
`bristo_m45_eval` database on 5545 and disposable regression database on 5546
are separate from this environment. No existing evaluation database is copied.

## Infrastructure and credentials

`compose.real-eval.yaml` creates project `bristo-m45c-real-eval`, database
`bristo_m45c_eval`, owner `bristo_m45c_owner`, volume
`bristo-m45c-real-eval_m45c_data`, and loopback port **5547**. Runtime role is
`bristo_runtime` on this separate server, with its own password. Both database
URLs must use `postgresql+psycopg`, `127.0.0.1`, 5547 and the exact database name;
URL query overrides and other targets are rejected. Runtime/owner passwords must
differ; never reuse passwords from other environments. Setup does not rotate an
existing role's credentials to make a connection succeed.

Use an approved credential manager to inject these **process environment** values,
without writing private `.env` files or putting passwords in shell history:

- `BRISTO_REAL_EVAL_POSTGRES_PASSWORD`: new owner secret for Compose.
- `BRISTO_REAL_EVAL_ADMIN_DATABASE_URL`: owner URL for preparation only.
- `BRISTO_REAL_EVAL_RUNTIME_DATABASE_URL`: runtime URL, using a different secret.

`RealEnvironment` reads only its namespace and no environment file. Ordinary
Settings are constructed without `.env` in this path and normal database/key
values are removed from the evaluation scope. The chat CLI refuses owner URLs
or owner-password variables in its process environment. Start it from a runtime-only
terminal after administrative preparation. Do not supply a real OpenAI key.

## Windows PowerShell setup

From the repository root, after credential-manager injection:

```powershell
$env:AI_PROVIDER = 'mock'
$env:AI_OPENAI_ENABLED = 'false'
$env:AI_OPENAI_SYNTHETIC_TRIAL = 'false'
$env:WHATSAPP_OUTBOUND_ENABLED = 'false'
$env:AI_SCHEDULING_ENABLED = 'false'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

docker desktop status
docker desktop start
docker compose -f compose.real-eval.yaml up -d --pull never
docker compose -f compose.real-eval.yaml ps

Set-Location backend
./.venv/Scripts/python.exe -m app.evaluation.real_cli setup
./.venv/Scripts/python.exe -m app.evaluation.real_cli prepare
./.venv/Scripts/python.exe -m app.evaluation.real_cli prepare --approve-fictional
./.venv/Scripts/python.exe -m app.evaluation.real_cli inspect
./.venv/Scripts/python.exe -m app.evaluation.real_cli schema-check
```

Docker Desktop must be running with its Linux engine. Use the supported local
execution context; on an access/engine failure report it rather than changing
permissions or replacing another container. The cached pgvector image is required;
`--pull never` prevents an implicit download. An occupied port must be investigated,
not freed by deleting another instance. Never run `docker volume prune`.

Preparation creates the 15 fictional variants and the 63 source knowledge
specifications through existing catalogue and knowledge lifecycle services.
Deliberately missing evidence is absent; conflicts remain unapproved. Explicit
approval does not produce vectors or publish knowledge. Initial inspection shows
zero indexed chunks. Manifest approval marks only evaluation fixture approval,
not real business approval.

## Offline indexing and interactive example

Create a clearly labeled replay fixture and inspect the capacity calculation:

```powershell
./.venv/Scripts/python.exe -m app.evaluation.real_cli example-replay --output-dir test-results/m45c-example
./.venv/Scripts/python.exe -m app.evaluation.real_cli capacity
./.venv/Scripts/python.exe -m app.evaluation.real_cli index-mock --fictional-only --replay test-results/m45c-example/example-replay.json --ledger test-results/m45c-example/cumulative.sqlite
./.venv/Scripts/python.exe -m app.evaluation.real_cli inspect
```

The replay's vectors are synthetic and stored with an **`offline-http:<digest>`**
embedding profile, never with a real model identity. Indexing snapshots approved
content, calls the existing embedding adapter through mock transport, rechecks
approval/content, then publishes through existing transitions. Existing published
vectors cannot be overwritten with a different profile. The same corpus/profile
can be indexed again without duplicate active publications or new HTTP calls.

An expired unpublished revision can be retired and replaced at most within the
two-attempt recovery bound. Original approval/deadline/history stay immutable.
A published-then-expired revision is not renewed. The fixture synchronizes to the
actual database expiry deadline, so initial preparation/indexing can take about
20 seconds. No arbitrary extra wait or expiry weakening is used. Record actual
chunk/revision totals; interrupted attempts can leave legitimate historical rows.

Next, use a runtime-only process. In this terminal remove the administrative
process variables (this does not edit any private file):

```powershell
Remove-Item Env:BRISTO_REAL_EVAL_ADMIN_DATABASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:BRISTO_REAL_EVAL_POSTGRES_PASSWORD -ErrorAction SilentlyContinue
./.venv/Scripts/python.exe -m app.evaluation.real_cli manual-mock --fictional-only --replay test-results/m45c-example/example-replay.json --ledger test-results/m45c-example/cumulative.sqlite --output-dir test-results/m45c-example/chat
```

Example session supported by that exact replay:

```text
/start
Nonstick frying pan price
24cm
28cm
Please answer in English
warranty
/inspect
/history
/report
/export
/reset
/end
/exit
```

The example replay supports only those exact customer messages. Other messages
need their own explicitly fictional mock HTTP response fixture; missing fixtures
fail safely and retain uncertain reservations. This is not a language model or a
new natural-language rule engine. No `/semantic` or gold-language override exists
in this runner. Language preferences must be typed as customer messages.

`scripted-mock` runs the existing 19 journeys / 45 turns using raw messages;
provide a replay containing responses for those messages. Expected semantic
deltas are never passed by the runner to analysis. Automated tests use test-owned
mock responses as oracles only to validate plumbing, not to claim language accuracy.
The real-evaluation path remains incapable of live requests in this release.

## Durable accounting and capacity consistency

Use **one ledger path** and unchanged manifest across indexing and chat to retain
cumulative admission limits. A changed manifest on an existing ledger is rejected.
Default limits are 400 HTTP attempts, 4,000,000 reserved tokens, a $5 simulated
envelope with admission limited to $4 (20% margin), no retries, 20-second request,
60-second turn and 2700-second run deadlines. The run deadline includes indexing
and any operator idle time between process launches. Expired runs do not silently
restart their clock. A new ledger is a new offline simulation, not authorization
for paid work or a way to erase previous results.

All prices are unapproved simulation rates in integer micro-USD: $1/M input,
$5/M output, $0.02/M embedding input. Full serialized payload/schema UTF-8 byte
count plus overhead is used as a conservative byte-tokenizer bound, **not byte/4**.
That bound is suitable for these offline tests; real model/tokenizer compatibility
and hosted accounting remain a paid-readiness prerequisite. Cached tokens are
charged conservatively as uncached; reasoning detail is tracked within total
output tokens, never added twice.

Before every mock HTTP attempt the independent SQLite WAL ledger commits token
and monetary reservations. Conversation rollback cannot erase them. OS file locks
reject duplicate owners. A crash leaves attempts unknown; recovery keeps their
reservations and stops. Missing/invalid usage, ambiguous transport failure or
HTTP error stops the ledger; no automatic retry or unknown-cost release occurs.
Actual paid cost is explicitly zero, separate from simulated reconciled and
unknown-reserved exposure. No payloads, database URLs or credentials enter it.
Successful validated vectors are journaled with the completed attempt using
profile/content-hash cache keys in the same SQLite transaction. A process restart
can attach those vectors without requesting them again; approval and evidence
eligibility are still rechecked in PostgreSQL. The cache contains synthetic
offline vectors, never a claim that real embeddings were generated.

Worst-case arithmetic for 45 turns plus 61 index inputs:

| Quantity | Worst case | Implemented default |
| --- | ---: | ---: |
| Attempts: 45 × (analysis + 4 embeddings + composition) + 61 | 331 | 400 |
| Tokens: 45 × [2 × (16,384 + 4096) + 4 × 8192] + 61 × 8192 | 3,817,472 | 4,000,000 |
| Simulated reservations, each rounded upward | $3.357284 | $4 admission, $5 envelope |

The original plan's 300-attempt/2.7M-token combined interpretation cannot cover
that worst case. `capacity` reports this explicitly for custom manifests rather
than claiming all work fits. Independent stages may have lower caps and stop
early. For separate planned stages, compatibility needs 60,000 rather than
50,000 worst-case tokens; the 45-turn chat-only stage needs 3,400,000 rather than
2,700,000. The eight/16-turn stage limits of 600,000/1,200,000 cover their declared
maximums without indexing. A $8.15 future cumulative proposal is still unapproved;
there is no paid authorization or automatic progression between stages.

`--manifest path.json` accepts a complete or partial JSON manifest using the
validated defaults. Models, simulated prices and tighter limits are configurable;
invalid dimensions, paid approval, retries, unknown tokenizer and mutually
inconsistent single-request limits are rejected. Larger context ceilings also
raise calculated capacity needs. All-worst-case completion is not a quality or
latency guarantee.

The request controller bounds the offline handler and response-read wait using a
daemon worker. A late mock result is discarded; it cannot update the ledger or
conversation transaction. This is not a claim of server-side cancellation or paid
billing cessation. Actual live-network cancellation, request metadata and real
tokenizer/rate-card verification require a subsequent paid-execution review and
separately authorized transport implementation.

## Measurements and reports

Terminal, `report.json` and `report.csv` share the same summary model, including
planned/completed/incomplete/unstarted work and stop reasons. CSV includes summary,
metrics, accounting, plans and turn records. Spreadsheet formula cells are escaped.
Metrics omit customer text, draft text, source quotes, headers, URLs and raw errors.
Fictional text is included only in separately labeled local native-review forms.
Do not type real customer information or secrets; a basic credential-input check
does not prove arbitrary text is free of personal data.

Separate measurements include:

- Model language, intent and requested-information agreement against held-out
  labels, not a single aggregate “AI accuracy” score.
- Exact product selection, expected requirement/comparison checks, and committed
  state transaction consistency. Null versus explicit general remains distinct.
- Required fact recall within each scope's top-three retrieved sources. This
  records retrieval before approved-fact coverage filtering. Multiple scopes are
  reported as a union, not mislabeled as a single global top-three.
- Proposed versus accepted factual claims, rejected claim count and final
  canonical completeness/condition coverage.
- Correct and unnecessary handoffs, failures, unknown/incomplete work and latency
  distributions with sample counts. Analysis/composition/query-embedding phase
  durations are exposed; DB retrieval/finalization are included in end-to-end time,
  not falsely claimed as independently measured phases.
- Per-attempt reservations, reported usage, cached/reasoning token metadata,
  simulated costs and unknown exposure. These are not actual OpenAI invoices.

`native-review-si.json`, `native-review-ta.json`, `native-review-si-Latn.json`
contain fictional input/server-rendered draft pairs, expected outcomes and empty
reviewer scores for comprehension, naturalness, terminology, condition fidelity
and code switching. Scores remain **pending**, never inferred from language codes.
Arrange fluent native reviewers; a second reviewer adjudicates critical issues.

### Natural conversation limitations and future rendering

The model proposes structured approved canonical claims. The server independently
validates and renders them. Final wording is therefore template-based, not
unrestricted OpenAI prose. This protects facts but can sound rigid/repetitive,
especially for multilingual greetings, transitions, empathy and multi-topic flow.
The simulator does not add unsent drafts as delivered context; this can constrain
natural conversation memory. Missing approved knowledge still falls back or hands
off even when a general model could improvise an answer.

A future separately scoped approach could accept a structured response plan with
approved fact IDs and tightly bounded conversational connectors, render all
numbers/conditions server-side, validate meaning/coverage and require native and
human review before use. Fail closed to current canonical rendering whenever the
plan cannot be validated. No unrestricted paraphrasing or free-form factual
generation is implemented here; “more natural” does not authorize removing checks.

## Docker Desktop and pgAdmin 4 inspection

Docker Desktop: select project **bristo-m45c-real-eval**, inspect only its postgres
container's status, loopback port 5547 and volume `m45c_data`. Never select the
mock-evaluation or normal project for reset/removal. Terminal inspection:

```powershell
docker compose -f compose.real-eval.yaml ps
docker compose -f compose.real-eval.yaml logs --tail 30 postgres
```

Do not post raw Docker environment inspections or database logs containing secrets.
To stop just the new environment, use `docker compose -f compose.real-eval.yaml stop`;
this retains its volume. Retirement is explicit via `real_cli retire --confirm-dataset`
using `bristo_m45c_eval:<dataset_digest>` in an administrative process. Volume
removal is a separate destructive operation and is deliberately not automated.

pgAdmin 4: register a new clearly named server **Bristo 4.5C fictional offline**,
host `127.0.0.1`, port `5547`, maintenance database `bristo_m45c_eval`, runtime user
`bristo_runtime`. Supply the separate secret privately; do not save/share it in
screenshots. Confirm database identity before opening tables. Use a read-only
Query Tool transaction; do not edit grid cells or run administrative SQL:

```sql
BEGIN READ ONLY;
SELECT current_database(), current_user;
SELECT count(*) AS fictional_variants FROM product_variants WHERE is_test_data;
SELECT status, count(*) FROM knowledge_revisions GROUP BY status;
SELECT embedding_model, count(*) FROM knowledge_chunks
WHERE embedding IS NOT NULL GROUP BY embedding_model;
SELECT count(*) AS publications FROM knowledge_publications;
SELECT count(*) AS outbound_rows FROM whatsapp_outbound;
ROLLBACK;
```

Expected model labels start with `offline-http:`, never a real model label.
Keep pgAdmin connections to development and persistent mock evaluation separate.

## Validation and remaining approvals

New permanent cases are in `backend/tests/test_real_evaluation.py`. The default
focused runner `tests/run_m45c.py` creates only a generated tmpfs PostgreSQL instance
on 5547, uses cached images/generated credentials and the existing Windows
temporary-directory preflight, and removes only its own container. It refuses an
occupied 5547. Do not launch the persistent new Compose environment on that port
while running disposable tests.

From `backend`, with the disabled external flags shown above:

```powershell
./.venv/Scripts/python.exe tests/run_m45c.py
./.venv/Scripts/python.exe -m ruff check .
git diff --check
./.venv/Scripts/python.exe -m alembic heads
```

Existing tests were not removed, skipped or weakened. No migrations or shared
database schema changes were introduced. The ordinary engine's new optional
evaluation scope validates exact dependencies, dedicated identity and fictional
ownership; ordinary callers still use the original mock-only gate. Optional
retrieval observation records source IDs without changing ranking/eligibility.

The full regression suite is **not run automatically**. The explicit future
`tests/run_m45c.py --guarded-full` entry point supplies the additional disposable
4.5C instance around the existing guarded full runner; it must be authorized
separately and requires the existing fixed-port mock-evaluation pause/restoration
procedure if 5545 is occupied. No permission to pause that persistent container
is inferred from this offline implementation request.

Exact focused results, diagnosed development failures and remaining risks are
recorded in `backend/test-results/m45c-offline/REPORT.md`. Independent acceptance,
the full guarded suite and later paid-execution model/budget/credential/retention
approval remain outstanding. No live model quality, real embedding recall,
native-language readiness or security audit is claimed.

Final focused validation: **75 passed in 90.12 seconds**, plus **35 existing
provider/trial-boundary unit cases passed in 4.33 seconds** in a separate run.
Each run reported the same single Starlette TestClient deprecation warning;
neither reported failures, errors or skips. Collection-only verification found
**749 cases (698 existing plus 51 new)**. Ruff and Git diff checks passed; Alembic
head is `a31d8e20c647` and isolated populated schema-drift validation passed.
The full 749-case suite was not executed.

### Acceptance addendum — 2026-12-24

The preceding implementation-stage pending status is historical. After separate
authorization, exactly one uninterrupted guarded full run passed **749 tests
(698 baseline plus 51 new), 0 failures, 0 errors, 0 skipped, 1 warning**, in
**2175.82 seconds (36:15)**. Ruff, Git diff checks, Alembic head
`a31d8e20c647` and isolated schema-drift verification passed. The original
persistent mock container was restored healthy with its original volume, and
before/after fingerprints matched across all 30 tables.

A separate reviewer agent with fresh context returned **APPROVE for the offline
scope**. Its one low-severity documentation synchronization finding is addressed
by this dated note; no source/test correction was needed. One additional small
mock-only analysis probe passed; the prior 75 focused and 35 provider-boundary
results were retained rather than rerun separately. The existing Starlette
deprecation warning and historical expiry uncertainty remain documented.

Consolidated evidence: `backend/test-results/m45c-acceptance/REPORT.md`, with
`reviewer-report.md` containing the independent findings. Offline validation and
acceptance are complete. Paid transport remains unavailable; real model/schema,
tokenizer/rate-card/accounting verification, credentials/retention decisions and
native-language review remain separately authorized prerequisites. This is not
approval to make paid requests, deliver messages or begin Milestone 5.
