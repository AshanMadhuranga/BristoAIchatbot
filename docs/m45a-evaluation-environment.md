# Milestone 4.5A — isolated offline evaluation data

This phase implements database/data preparation and scripted mock validation only.
There is no interactive chat simulator, real-provider authorization or paid
evaluation runner within the original 4.5A scope. The subsequent offline simulator
is documented in [Milestone 4.5B](m45b-chat-simulator.md); 4.5C remains unimplemented.

## Isolation and configuration

`compose.eval.yaml` defines a separate local PostgreSQL/pgvector instance on
**127.0.0.1:5545**, database **bristo_m45_eval**, with its own named volume.
The existing development/test instance, its roles, volumes and provisioning tools
are unchanged. The evaluation instance uses `bristo_eval_owner` for setup and a
separately credentialed `bristo_runtime` role. Reusing that role name in a separate
instance preserves existing migration, runtime and evidence contracts; credentials
and data are not shared with the development instance.

`EvaluationSettings` reads only these process environment variables:

| Variable | Required target |
|---|---|
| `BRISTO_EVAL_ADMIN_DATABASE_URL` | `postgresql+psycopg://bristo_eval_owner:<URL-encoded-evaluation-owner-password>@127.0.0.1:5545/bristo_m45_eval` |
| `BRISTO_EVAL_RUNTIME_DATABASE_URL` | Same endpoint/database; user `bristo_runtime` and a different password |
| `BRISTO_EVAL_POSTGRES_PASSWORD` | Owner password, used by Compose to initialize its separate volume |

Provide passwords through an approved process environment/credential manager. Do
not paste them into logs or commit them. This tooling never edits `.env`,
`.env.migrations` or other private environment files. It refuses other database
names, the development port, remote endpoints, URL query overrides and shared
owner/runtime passwords. Configuration is immutable after validation.

The cached `pgvector/pgvector:pg16` image must already exist. Compose uses
`pull_policy: never`; validation uses `--pull=never`. No download is performed.
The existing application settings must remain development/mock-only, with
OpenAI, synthetic live trial, scheduling and WhatsApp outbound disabled.

## Repeatable setup and import

After injecting the separate credentials, run from the repository root:

```powershell
docker compose -f compose.eval.yaml up -d --pull never
docker compose -f compose.eval.yaml ps
```

From `backend`, using the project Python environment:

```powershell
./.venv/Scripts/python.exe -m app.evaluation setup
./.venv/Scripts/python.exe -m app.evaluation import
./.venv/Scripts/python.exe -m app.evaluation inspect
./.venv/Scripts/python.exe -m app.evaluation import --approve-fictional
./.venv/Scripts/python.exe -m app.evaluation inspect
```

`setup` validates the connected database, creates only its isolated runtime role
when absent, verifies its existing credentials on subsequent runs, applies the
unchanged Alembic migration chain and checks drift. It reuses the existing runtime
grant/validation procedure. It does not rotate existing secrets or invoke the
normal development provisioning command.

The initial import creates 15 draft variants and a version/digest marker, without
embeddings or published knowledge. Explicit `--approve-fictional` approves the
fictional catalogue and installs knowledge through `approve_variant`,
`create_revision`, review transitions, `index_document` and publication transitions.
This is an offline fixture review, **not Bristo business approval or authenticated
staff authorization**. Native-language review remains pending.

Rerunning the same approved import verifies source identities, attributes,
aliases and manifests, resumes an interrupted import and avoids duplicate rows.
It preserves the dataset's original approval timestamp. A different source digest,
unrecognized data or an archived dataset fails instead of silently overwriting
or republishing it. This is a serial operator workflow; concurrent administrative
imports are not a promised feature.

The expired scenario is installed last, published while valid and then awaited
against its PostgreSQL deadline. Its 20-second validity window is not extended to
obtain a pass. No backdated publication or disabled expiry check is used.

### Interrupted expiry-fixture recovery

The independent review reproduced a gap in the original resumability claim: an
interruption after approval but before publication could leave an unpublished
revision whose deadline had passed. Retrying that same revision correctly failed
the core publisher, leaving the dataset incomplete. The original 566-case passing
run did not cover this boundary; it is retained as historical evidence, not proof
that recovery was correct.

The evaluation importer now detects an expired approved attempt with no publication
head. For the finite expiry fixture only, it retires that attempt through the
existing lifecycle API and creates/reviews/approves a fresh fictional revision in
the same transaction. The new revision has its own 20-second deadline. Every old
manifest, original expiry timestamp, approval field, chunk and audit event remains
unchanged; retirement appends its normal audit event. It never edits an existing
deadline or publishes expired evidence.

If expiry crosses during indexing or while the core publisher obtains its locks,
the importer may prepare and index a replacement. There are at most **two indexing/
publication attempts per invocation**. A second confirmed expiry stops with a
clear resumable error; a later invocation can recover the remaining unpublished
attempt. Other publisher rejections propagate instead of being treated as expiry.
This bounded offline recovery does not authorize external retries or live calls.

Already published expired evidence is never renewed. Completed imports reuse its
existing publication head without adding revisions. Revision selection follows
monotonically allocated chunk positions under the document lock, not timestamp or
UUID ordering. Retirement now visits the complete history and remains idempotent.

Serial operator use remains the supported contract. An interruption or slow host
may require another invocation; success is never fabricated. Recovery requires
the same reviewed bundle and still fails on altered evidence or a retired dataset.

## Versioned fictional knowledge

Assets are packaged with the backend wheel under `app/evaluation/data/`:

- `catalogue-v1.json`: exact snapshot of all 15 existing fictional variants across
  the NF, CF, NC, CC and HP families. Existing sizes, coatings, prices and warranty
  periods are retained. Its original catalogue version remains 0.1; the containing
  evaluation dataset and knowledge/journey version are 1.0.0.
- `knowledge-v1.json`: canonical policies, conditions, care/usage/cooking codes,
  explicit evaluation-only compatibility overrides, FAQ references and handoff
  cases. Unlisted compatibility remains unknown.
- `journeys-v1.json`: multilingual messages, scripted semantic deltas and expected
  business outcomes. Expected values/conditions resolve from canonical fact
  references rather than a second independently maintained price/policy list.

Dataset version: **1.0.0**. All source products and imported rows are fictional.
The knowledge builder produces **63 specifications**; the deliberately missing
specification is not installed. After an uninterrupted approved import, there are **62 revisions**:
60 published (including one now expired), one conflicting revision in review and
one withdrawn/retired revision. **61 chunks** retain deterministic mock embeddings.
Publication status alone is not current eligibility.
Recovered imports additionally retain retired attempts and their chunks/audit.
Those historical counts may exceed 62 revisions/61 indexed chunks; they do not add
knowledge specifications or duplicate active publication heads.

| Subject | Supported fictional evidence |
|---|---|
| Products/specifications/prices | All 15 sizes/coatings and exact SKU prices in LKR |
| Warranty | Exact SKU periods; manufacturing-defect limitation, receipt requirement, wear/accident exclusions and staff assessment |
| Delivery | Direct delivery unavailable; no retailer-delivery promise |
| Returns | Seven-day review window; unused/original packaging, receipt and staff assessment; no automatic refund |
| Cleaning and usage | Existing soft-sponge/cooling/low-medium-heat/no-empty-preheating codes |
| Cooking | Existing general guidance codes only; no invented recipes or product-suitability assurance |
| Compatibility | Explicit fictional overrides for TEST-NF-24, TEST-CF-26 and TEST-NC-22; all other compatibility stays unknown |
| FAQ/handoff | Canonical fact references and expected handoff routes; no staff contact, refund or business action is executed |

The older catalogue's unverified compatibility text is superseded only by the
explicitly labelled new fictional overrides in this evaluation bundle. Richer
specifications, oven suitability, retailer lookup, live inventory, discounts and
complete recipes remain unsupported; no new fact predicate or renderer is added.

### Deliberately unavailable warranty evidence

| Variant | Fixture mechanism | Expected customer outcome |
|---|---|---|
| TEST-HP-16 | Specification present in source but no knowledge revision installed | Insufficient knowledge |
| TEST-HP-18 | Two differing periods, explicit conflict flag; remains in review | Insufficient knowledge |
| TEST-HP-20 | Approved/indexed/published, then retired through the lifecycle API | Insufficient knowledge |
| TEST-NC-18 | Published while valid, then expired by database clock | Insufficient knowledge |

These examples preserve the existing outcome contract: unavailable evidence does
not necessarily mean `human_handoff`; the existing insufficient-knowledge response
already recommends staff confirmation. Explicit complaints, refund actions,
unknown stock and unsupported staff/action requests use human handoff.

## Multilingual benchmark and limitations

There are **19 journeys / 45 turns** covering English, Sinhala, Tamil, Singlish,
Sinhala–English and Tamil–English. Each language has a multi-turn ambiguous-family
request, size clarification, size/price correction and explicit response-language
change. Additional journeys cover comparisons and selection, coating-family size
correction, requirement retention/removal, cooking separation, delivery/returns,
refund actions, care/complaints, explicit staff requests, unknown products and all
four unavailable-evidence scenarios.

Every journey is marked **native review pending**. Scripted understanding and
topic-specific deterministic vectors test application contracts; they do not
measure real NLP, semantic embedding recall or natural-language accuracy. The
mock composer selects from supplied approved facts independently of expected
answers. Tests compare outcomes, state, canonical references, rendered values and
conditions, citations and mandatory review. Nothing is sent to a customer.

Benchmark deltas and expected answers are test fixtures; do not supply them as
inputs to a later real model. The current context builder still excludes unsent
assistant drafts. This phase does not mark drafts as sent or change conversation
history behavior.

## Inspection and cleanup

`inspect` returns non-secret metadata: version/digest, dataset state, approval
timestamp, variant/revision counts, indexed chunks and native-review status.
It does not print credentials, customer content or provider payloads.

Review the three source assets and generated canonical facts before approval.
For read-only database inspection, connect only to `bristo_m45_eval` on port 5545
and verify the target before inspecting the fictional records:

```sql
SELECT current_database(), current_user;
SELECT sku, size_cm, coating, status, attributes
FROM product_variants ORDER BY sku;
SELECT kind, status, valid_from, valid_until, manifest->'facts' AS canonical_facts
FROM knowledge_revisions ORDER BY kind, id;
```

Use the evaluation credentials, not normal application credentials. These queries
are inspection instructions, not a new approval or a change to stored evidence.

To withdraw only this dataset while preserving review history:

```powershell
./.venv/Scripts/python.exe -m app.evaluation cleanup --confirm-dataset bristo_m45_eval:1.0.0
./.venv/Scripts/python.exe -m app.evaluation inspect
```

Cleanup uses normal retirement transitions, removes publication heads through
those transitions and archives the evaluation variants and marker. It is
repeatable, preserves immutable facts/audit and prevents silent re-import into
the archived dataset. It does not drop databases, delete customer histories,
disable triggers, change permissions or prune Docker resources.

To rebuild a persistent evaluation dataset from scratch, stop **only** this
Compose project. If permanent deletion of its fictional data is intended, verify
the named volume's project/volume labels before removing that exact volume:

```powershell
docker compose -f compose.eval.yaml down
docker volume inspect bristo-m45-eval_m45_eval_data --format '{{json .Labels}}'
# Proceed only if labels identify project bristo-m45-eval and volume m45_eval_data:
docker volume rm bristo-m45-eval_m45_eval_data
```

The final command permanently deletes this evaluation instance's audit/data.
Never substitute a development/test volume or use pruning commands. Repeat the
setup/import steps with the approved evaluation credentials afterward. No such
persistent-volume deletion is performed by the validation runner.

## Guarded validation

Use the supported outside-sandbox Windows execution context if required for
Docker and pytest temp directories. From `backend`:

```powershell
$env:AI_PROVIDER='mock'
$env:AI_OPENAI_ENABLED='false'
$env:AI_OPENAI_SYNTHETIC_TRIAL='false'
$env:WHATSAPP_OUTBOUND_ENABLED='false'
$env:AI_SCHEDULING_ENABLED='false'
$env:PYTEST_ADDOPTS='tests/test_evaluation_environment.py'
./.venv/Scripts/python.exe tests/run_m45a.py
Remove-Item Env:PYTEST_ADDOPTS -ErrorAction SilentlyContinue
./.venv/Scripts/python.exe tests/run_m45a.py
./.venv/Scripts/python.exe -m ruff check .
git diff --check
```

`run_m45a.py` refuses an occupied evaluation port, requires the cached image,
generates process-only credentials and starts a uniquely named temporary
evaluation container with tmpfs data. It calls the existing guarded backend runner
for the full suite, retaining its normal disposable-test boundary and temp
preflight. It stops only its generated container afterward. Existing containers
and named volumes are not replaced. The evaluation fixtures exercise real
migrations and runtime connections on `bristo_m45_eval`; the existing 531 tests
still use their existing isolated/disposable database.

Plain pytest without evaluation credentials intentionally cannot execute the new
database integration fixtures. Use the wrapper above for complete coverage; a
full acceptance result must have no skipped evaluation cases.

## File inventory

- `compose.eval.yaml`: dedicated persistent local instance and separate volume.
- `backend/app/evaluation/config.py`: separate, immutable target/credential configuration.
- `backend/app/evaluation/environment.py`: existing migrations and runtime provisioning
  applied only to the evaluation instance.
- `backend/app/evaluation/knowledge.py`, `dataset.py`: versioned canonical source,
  repeatable staged imports, inspection and lifecycle retirement.
- `backend/app/evaluation/benchmarks.py`: scripted journeys and canonical expectations.
- `backend/app/evaluation/__init__.py`, `__main__.py`: package and offline data CLI.
- `backend/app/evaluation/data/`: three versioned JSON assets described above.
- `backend/tests/run_m45a.py`: temporary separate instance around the guarded suite.
- `backend/tests/test_evaluation_environment.py`: the original 35 cases plus five
  recovery cases covering approval/indexing interruptions, expiry at publication,
  repeated recovery, bounded retries, historical/audit preservation, unchanged
  unrelated records and normal retirement.
- `backend/pyproject.toml`: package the evaluation JSON assets; no dependency changes.
- `README.md`, this document: setup, import, inspection, cleanup and scope guidance.

Existing application services, migration files, normal provisioning/import
restrictions and the original tests are unchanged.

## Validation ledger and review status

Original implementation checkpoint: the complete guarded execution passed **566 tests**: all **531 existing
cases** plus **35 new cases**, with **zero failures, errors or skips** and one
existing Starlette/httpx deprecation warning, in **2427.62 seconds** (40:27.62).
The case-ID comparison normalizes fixture-generated UUIDs and finds no missing
original cases. This is offline functional validation, not a real-model score.

| Development validation | Passed | Failed | Errors | Skipped | Warnings | Seconds |
|---|---:|---:|---:|---:|---:|---:|
| Initial importer run | 14 | 0 | 19 | 0 | 0 | 68.48 |
| After approval-field correction | 17 | 16 | 0 | 0 | 0 | 63.97 |
| After market configuration correction | 24 | 11 | 0 | 0 | 0 | 78.38 |
| Final focused validation | **35** | **0** | **0** | **0** | **0** | **87.65** |
| Complete guarded backend suite | **566** | **0** | **0** | **0** | **1** | **2427.62** |

Each targeted rerun followed the identified correction; no complete suite was
repeated. Prior failed logs remain preserved, not reclassified as passing evidence.
The specific corrections were:

- Approval-marker autoflush initially violated the existing approval constraint;
  timestamp sampling was moved before the state mutation, without relaxing it.
- The first journey configuration used the default market instead of the bundle's
  LK market; the mock fixture now explicitly uses the bundle scope.
- A new rendering assertion initially supplied a dictionary instead of a validated
  fact object; the assertion helper was corrected without changing outcomes.
- The wheel build required the supported Windows context after sandbox temporary
  directory denial; an offline build then included all three JSON assets.

Additional completed checks:

- The dedicated evaluation database ran the unchanged Alembic upgrade/check
  successfully twice during each integration setup; repeat setup kept credentials.
- Repository head is still **a31d8e20c647**. An explicit final check on the existing
  isolated `bristo_phase2_test` database reports that head and **No new upgrade
  operations detected**. Existing populated migration round trips and audit
  downgrade-refusal cases passed in the full suite. No migration is introduced.
- Ruff and `git diff --check` passed. The dedicated Compose configuration passed
  offline validation. The wheel built with `--no-index --no-deps
  --no-build-isolation`; no packages were downloaded or installed.
- Runtime connections verified all 19 journeys / 45 turns, review-required
  outcomes and citations, negative evidence exclusion, zero outbound/queue rows,
  interrupted-import recovery and idempotent retirement. Cleanup leaves immutable
  facts and audit while removing all publication heads; re-import refuses an
  archived dataset.
- All temporary validation containers were removed. The existing normal
  PostgreSQL container remained healthy. No persistent evaluation instance or
  private credentials are left configured by validation; operators create their
  persistent instance with their own approved evaluation credentials.

Evidence is retained under ignored `backend/test-results/m45a/`: focused logs,
`full-suite.log`, `coverage-verification.json`, `schema-check.log`, wheel build
logs and the wheel. Overlapping focused/full executions are not additional
distinct coverage.

Remaining limitations: native review is pending; scripted understanding/topic
vectors do not establish real language or embedding quality; the supported
canonical vocabulary is unchanged; persistent operator setup requires separately
managed credentials. None is represented as implemented 4.5B/4.5C functionality.
The subsequent independent review identified the interrupted-expiry import defect
described above. Its focused correction and new validation results are recorded
below; the original green run does not erase that finding. Native review and
separate authorization remain required before any later real-provider work.

### Focused recovery correction validation

The focused evaluation group passed **40 cases in 368.79 seconds**, with zero
failures, errors, skips or warnings. This includes five permanent recovery
regressions: interruption after approval, interruption inside indexing, expiry
during publication, repeated interrupted recovery and repeated expiry reaching
the bounded two-attempt limit. One uninterrupted guarded full run then passed
**571 cases in 3252.74 seconds**, with **zero failures, errors or skips** and one
existing Starlette/httpx deprecation warning. Comparison with the retained
566-case log confirms every original case remains passing, with exactly these
five additions; `coverage-verification.json` records the comparison. New tests use additional
fictional documents in the isolated evaluation instance; the original 63
specifications and all existing assertions remain intact. Each test verifies old
deadlines, approval metadata, chunks and audit events, a single published-then-
expired replacement, subsequent import idempotence, retirement and no changes to
unrelated catalogue/evidence records. No core lifecycle or migration is changed.

The original independent-review reproduction was also repeated in a fresh
isolated evaluation instance: interruption of the original expiry document after
approval, waiting past its actual database deadline, then resuming the full
import. Recovery succeeded, retained the old deadline and approval, published a
fresh revision before its own deadline, preserved the published-then-expired
scenario and remained idempotent. Normal retirement then succeeded. This
controlled probe is not counted as an additional regression case. Before the
correction, the same scenario left the dataset draft and raised `Publication
changed or revision not ready`.

Correction files are `backend/app/evaluation/dataset.py`,
`backend/tests/test_evaluation_environment.py` and this document. Evidence is
retained under ignored `backend/test-results/m45a-recovery/`. An offline wheel
build succeeded from a clean short staging directory; all seven evaluation
Python files and three JSON assets match the workspace. The initial build hit a
Windows path-length failure and left stale build metadata that blocked its next
attempt; both failed logs remain retained. No dependencies were downloaded or
installed, permissions changed or existing directories removed.

The original synthetic OpenAI trial completion, timeout and rate-limit cases all
passed in this full run. Existing populated migration round trips for queue,
discovery, knowledge revision, integrity, processing policy and product variants
also passed, as did legacy-row preservation and audit downgrade refusal. The
repository migration head remains `a31d8e20c647`; no migration is introduced.
The final explicit check against isolated `bristo_phase2_test` reports that head
and **No new upgrade operations detected**. Final Ruff and `git diff --check`
passed. Temporary validation containers were removed; the existing normal
PostgreSQL container remained healthy.
A fingerprint comparison found all 64 pre-M4.5A application/migration source
files unchanged. The correction retains the existing 20-second fictional expiry
window: repeated inability to publish in time stops with a resumable error after
two attempts per invocation. Retired recovery history intentionally accumulates;
recovery is not a history purge or an extension of any existing revision.

No remaining functional blocker was observed for this focused correction.
Recommendation: submit Milestone 4.5A for independent acceptance review. Native
language review, real-provider quality evaluation and the interactive simulator
remain separately scoped prerequisites/work, not results of these offline tests.

No real-provider requests, automatic scheduling, sends, private environment-file
edits or normal database data operations are part of this phase. No security
audit or real model/native-language evaluation is claimed. Existing separately
scoped specialist-review prerequisites remain. The historical M4.4 expiry failure
also remains documented as unexplained; this phase does not claim to fix it.
