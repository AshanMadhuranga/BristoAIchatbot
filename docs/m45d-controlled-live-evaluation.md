# Milestone 4.5D — controlled live activation infrastructure

Implementation is validated offline. **No paid execution, model choice, API key or
spending approval is granted by this document.** Live execution is disabled by
default. The accepted 4.5C mock CLI remains supported, with its original mock
manifest and `offline-http:` vector identity. The new CLI is separate.

## Authorization and isolation

Use only the existing dedicated real-evaluation environment:
`127.0.0.1:5547/bristo_m45c_eval`, project `bristo-m45c-real-eval` from
`compose.real-eval.yaml`. Never use normal Bristo or `bristo_m45_eval` on 5545.
Reuse the 4.5C setup and explicit fictional approval instructions, with separate
owner/runtime passwords and no private `.env` file changes. Normal application
OpenAI flags, WhatsApp outbound and scheduling stay disabled even during a future
explicit paid run; only the scoped runner receives live dependencies.

Preparation uses the versioned 15-variant fictional catalogue and 63 knowledge
specifications through existing lifecycle services. Initial preparation generates
no embeddings. A corpus previously published with synthetic vectors cannot be
overwritten with a real profile. It needs a separately confirmed fresh real-evaluation
instance/volume; do not delete, repurpose or copy the persistent mock database.
No new persistent real-evaluation volume was created by the offline tests.

A paid run needs **all** of these:

1. User approval for its exact purpose/stages and dollar exposure.
2. A reviewed `LiveManifest` with exact response/embedding model IDs, 1536 dimensions,
   preprocessing, tokenizer/model compatibility review, versioned rate card,
   bounded requests/tokens/spend and deadlines. No automatic model substitution.
3. A separate operator receipt binding manifest digest, dataset digest, exact
   database target, approved OpenAI project ID, absolute cumulative ledger path,
   UTC validity window, reviewer identity and per-stage limits. Proposal placeholders
   are rejected. Receipt changes cannot replace an existing ledger authorization.
4. `--enable-paid` and exact `--confirm I_APPROVE_PAID_FICTIONAL_EVALUATION` on the
   individual foreground command. There is no automatic stage progression.
5. A dedicated project-scoped credential injected as `BRISTO_PAID_EVAL_API_KEY`
   by an approved secret manager into that process only. No credentials are needed
   for proposal creation, implementation, offline tests or reports.

The receipt is an explicit local operator authorization record, not a digitally
signed identity system. Protect its file/ledger using the existing workstation
access controls. Do not share secrets or assume local receipt approval replaces
organizational permission. Runtime chat processes must contain no owner DSN or
owner-password variable. Index preparation is a separate operator process.
Use distinct operator/runtime API keys for the same approved project if required;
the physical request sets the receipt's `OpenAI-Project` header.

## Current model/pricing proposal — not selected or authorized

Official documentation checked during this implementation:

- [GPT-6.1 Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra):
  candidate for Responses understanding and canonical-claim selection; supports
  Structured Outputs and `reasoning.effort=none`. Listed Standard short-context
  input $1/M, cached input $0.05/M, output $5/M. Listed cache writes range from
  $1.25/M for 30-minute retention to $2.50/M for 12 hours. The proposed conservative
  reservation/uncached reconciliation envelope uses **$2.50/M** to cover that
  uncertainty rather than assuming every uncached input is billed at $1/M.
- [text-embedding-3-small](https://developers.openai.com/api/docs/models/text-embedding-3-small):
  candidate with explicit 1536 dimensions, listed $0.02/M input tokens.
- [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs):
  validate the exact schemas and refusal/incomplete/error handling; structured
  JSON is not proof of factual correctness.
- [Data controls](https://developers.openai.com/api/docs/guides/your-data):
  API data is not trained on by default absent opt-in, but abuse-monitoring retention
  can apply. `store=false` is not Zero Data Retention. Review account policy before
  supplying fictional data. No hosted files, tools, remote conversation state,
  background mode or third-party endpoints are enabled.

Prices/access can change. The user must choose the exact available model IDs
(pin a snapshot when available), verify the returned model identity, review
parameters/rates and approve them. A changed or missing returned model stops
admission; no fallback model is selected. Unknown cache-write splits remain
conservatively accounted and local figures are estimates, not provider invoices.

The tokenizer profile uses a full serialized UTF-8 byte upper bound plus framing
margin, never bytes/4. It covers instructions/schema/catalogue/sources and reserves
the full bounded output, including reasoning within output usage. The operator
must name and verify the exact model's byte-BPE compatibility before marking
`tokenizer_reviewed=true`; this is not an unverified model-name-to-tokenizer guess.
Hosted usage exceeding that bound stops the run and remains conservatively
reserved for investigation. This infrastructure does not guarantee provider
billing ceilings or a proprietary tokenizer's behavior before live compatibility
verification.

## Preparation commands — safe, offline and credential-free

From `backend`, with the disabled external flags used by 4.5C:

```powershell
./.venv/Scripts/python.exe -m app.evaluation.live_cli proposal --scope compatibility --output-dir test-results/m45d-proposal
./.venv/Scripts/python.exe -m app.evaluation.live_cli inspect-manifest --manifest test-results/m45d-proposal/manifest.proposed.json
```

`--scope initial` proposes compatibility/index/smoke; `--scope all` additionally
proposes pilot and benchmark. All outputs have approval flags **false**, an
unapproved reviewer/project/tokenizer/rate label, and no key. They are deliberately
not runnable authorizations. Do not toggle approval fields without user approval
and the actual reviews. After approved edits, recompute the manifest digest using
`inspect-manifest` and place it in the operator receipt. Set a real unique
authorization ID, approved project, absolute ledger path, valid UTC window and
only approved stages. Store approved files separately from proposal history.

### Tentative budgets

| Stage | Attempts | Tokens | Admission USD | Stage deadline |
| --- | ---: | ---: | ---: | ---: |
| Compatibility: two Responses + two embeddings | 4 | 60,000 | $0.20 | 120s |
| Fictional corpus indexing | 70 | 600,000 | $0.05 | 600s |
| Eight-turn multilingual smoke | 50 | 600,000 | $1.00 | 600s |
| Sixteen-turn pilot | 100 | 1,200,000 | $2.00 | 1200s |
| Existing 19-journey/45-turn benchmark | 300 | 3,400,000 | $7.00 | 2700s |

**Recommended first paid authorization: compatibility only, $0.25 total envelope,
$0.20 locally admitted**, with four physical attempts and no retries. This is a
proposal, not authorization. Full input/output reservations at the proposed
maximum rates fit that admission bound. Initial three stages propose $1.5625
envelope/$1.25 admission. All five propose $12.8125 envelope/$10.25 admission.
No money was spent to prepare these proposals.

For each maximum turn budget count one analysis, up to four scoped embeddings and
one composition. Full chat-only worst-case tokens are 45 × 73,728 = 3,317,760,
within the 3.4M proposed stage cap. Indexing is separate. At the conservative
reservation rate, 45 maximum turns cost at most about $5.56 before indexing,
so the earlier planning $5 chat ceiling is not presented as enough to cover that
worst case. Every custom stage and cumulative manifest is checked; a ceiling is
permission to stop, not a promise of completion. Execution deadlines can stop a
slow workload before its token/attempt capacity is exhausted.

## Commands reserved for later explicit paid approval — DO NOT EXECUTE NOW

Before any of the following, the operator must complete the approval/credential
steps above. Approved filenames below are placeholders, not supplied approvals.

```powershell
./.venv/Scripts/python.exe -m app.evaluation.live_cli compatibility --manifest path/to/approved-manifest.json --authorization path/to/approved-authorization.json --enable-paid --confirm I_APPROVE_PAID_FICTIONAL_EVALUATION --output-dir test-results/m45d-paid/compatibility
./.venv/Scripts/python.exe -m app.evaluation.live_cli index --manifest path/to/approved-manifest.json --authorization path/to/approved-authorization.json --enable-paid --confirm I_APPROVE_PAID_FICTIONAL_EVALUATION --output-dir test-results/m45d-paid/index
```

Compatibility checks the schemas, approved fictional canonical claims and vectors;
it does not measure end-to-end accuracy. Existing knowledge integrity is checked
before requests. Indexing needs the separately scoped operator database credential.
It indexes approved content and publishes only through existing transitions.
Expiry recovery is bounded; historical approval/expiry is immutable and published
expired revisions are not renewed. Cached matching vectors can resume safely,
but evidence eligibility is rechecked rather than cached.

In a runtime-only process, after removal of owner URL/password variables and only
if those stages are approved:

```powershell
./.venv/Scripts/python.exe -m app.evaluation.live_cli smoke --manifest path/to/approved-manifest.json --authorization path/to/approved-authorization.json --enable-paid --confirm I_APPROVE_PAID_FICTIONAL_EVALUATION --output-dir test-results/m45d-paid/smoke
./.venv/Scripts/python.exe -m app.evaluation.live_cli pilot --manifest path/to/approved-manifest.json --authorization path/to/approved-authorization.json --enable-paid --confirm I_APPROVE_PAID_FICTIONAL_EVALUATION --output-dir test-results/m45d-paid/pilot
./.venv/Scripts/python.exe -m app.evaluation.live_cli benchmark --manifest path/to/approved-manifest.json --authorization path/to/approved-authorization.json --enable-paid --confirm I_APPROVE_PAID_FICTIONAL_EVALUATION --output-dir test-results/m45d-paid/benchmark
```

The smoke uses two turns per English/Sinhala/Tamil/Singlish; pilot uses four per
language. Benchmark uses all existing 19 journeys / 45 turns. Texts alone enter
understanding; expected semantics/language are evaluator-only. `--manual` on an
approved chat stage starts the interactive terminal with start/reset/end/history,
inspection and export commands. Type fictional messages only. No semantic override
or message delivery is supported. Keep the same immutable authorization and ledger
through its permitted stages; never create a new ledger to evade a stopped budget.
A later separate authorization must explicitly account for earlier exposure.

## Actual transport, accounting and cancellation behavior

Only the fixed HTTPS `api.openai.com` Responses/Embeddings endpoints are reachable
through the controlled physical path. TLS verification stays enabled; environment
proxy inheritance, redirects and automatic retries are disabled. No transport is
started by import, proposal generation or constructing settings. Actual dispatch
requires an approved receipt, correct database context and a committed reservation.
Each reservation yields one durable physical-dispatch record bound to its payload;
it cannot be reused for a second physical attempt.

The network runs in a spawned child process. The parent bounds the request/response
wait and terminates/kills the child on timeout, with at most two seconds of local
cleanup allowance. Late results cannot update ledger or conversation state. A
local termination does **not** prove that OpenAI stopped processing or billing;
keep that attempt unknown/reserved, stop and reconcile later. Tests use only a
non-network sleeping child fixture for this path.

SQLite reservations are durable before every physical attempt and independent of
conversation transactions. Retry default is zero and cannot be increased through
the live manifest. Stage and global attempt/token/spend clocks share one immutable
receipt/ledger. Crash recovery retains unresolved reservations and prevents fresh
admission; it does not replay uncertain calls. Provider input/output, cached input,
reasoning and embedding usage reconcile separately. Reasoning is part of output,
not added twice. Missing usage/details or a mismatched model stops with conservative
unknown exposure. Provider-side invoices/limits are a separate layer; local limits
are not an absolute external billing guarantee.

Reports distinguish `controlled_live_evaluation`, `controlled_live_mock_http` and
the original offline replay mode. Live invoice cost remains unknown (`null`)
instead of falsely reporting zero. Reconciled estimates, unknown reservations,
stage/authorization identity and per-attempt usage remain explicit. Keys, DSNs,
headers, raw provider errors and hidden reasoning text are not exported.

## Inspection and language review

Docker Desktop: inspect only project **bristo-m45c-real-eval**, its loopback 5547
binding and `m45c_data` volume. The persistent mock project is a different resource.
Use the 4.5C guide's setup/status commands; never prune/reset another environment.
pgAdmin 4: register a separate connection to `127.0.0.1:5547`, maintenance database
`bristo_m45c_eval`, runtime role `bristo_runtime`; supply its password privately.
Confirm `current_database()` and use `BEGIN READ ONLY` for inspection.

```sql
BEGIN READ ONLY;
SELECT current_database(), current_user;
SELECT embedding_model, count(*) FROM knowledge_chunks
 WHERE embedding IS NOT NULL GROUP BY embedding_model;
SELECT status, count(*) FROM knowledge_revisions GROUP BY status;
SELECT count(*) FROM whatsapp_outbound;
ROLLBACK;
```

Real vector profiles start `openai-live:`. Test profiles start `live-test-http:`;
4.5C replay profiles start `offline-http:`. They cannot substitute for one another.
No test vector is published under a real profile. Changing model/preprocessing
requires a new properly prepared corpus, never overwriting immutable publications.

Review JSON/CSV summaries, stop reasons, attempt ledger and per-language slices.
Sinhala, Tamil and Singlish forms remain pending until fluent humans score the
fictional input/draft pairs. Factual output is still server-rendered from validated
model-selected claims; native naturalness is not evidence of unrestricted model
generation. Missing information, complaints, unsupported actions and refunds keep
the existing clarification/handoff and mandatory review behavior. No draft is sent.

## Validation and remaining gates

`tests/run_m45d.py` creates only disposable PostgreSQL on 5547 and mocks all HTTP.
Its module fixture resets only that generated schema before the original 4.5C
tests run. A separate disposable-run marker is required; this cleanup is never
part of an operator command. Focused tests cover activation, immutable receipts,
actual usage boundaries, deadlines, crash recovery, profiles and grounded raw chat.
The mandatory full run retains all 749 baseline cases plus the new cases, with
before/after preservation checks and restoration of the persistent 5545 container.
No automatic full-suite rerun is allowed. Evidence and independent findings belong
in `backend/test-results/m45d-acceptance/REPORT.md`.

Live model/schema availability, proprietary tokenizer behavior, provider billing,
regional/retention settings and native quality remain unverified until separately
authorized paid evaluation and human review. The historical intermittent expiry
failure's cause remains unknown; do not claim a passing regression resolves it.
No security audit or restricted specialist work is claimed. No Milestone 5,
customer data import, WhatsApp outbound or scheduling is included.

### Historical validation/acceptance addendum - before the corrected full run

Exactly one authorized full run passed **790 tests, 0 failed/errors/skipped,
1 existing deprecation warning in 3769.89 seconds**. The original mock container
was restored healthy with matching fingerprints across all 30 tables.

The fresh-context reviewer then identified a High deadline-enforcement defect:
the wait budget omitted authorization/stage expiry and could become stale during
database admission. That defect was corrected within the approved scope. All
five deadline cutoffs now bound remaining time, and physical dispatch recomputes
after admission and checks again before spawning, waiting and accepting a result.
**18 targeted offline cases passed in 20.06 seconds**, including six new
deterministic deadline regressions. The reviewer independently approved R1 closure.

The corrected collection is **796 cases (749 baseline plus 47 new)**. The full
790-case pass predates the correction; it is not a full pass of this corrected
tree. No second full suite was run because authorization allowed exactly one.
Overall acceptance is **CHANGES REQUIRED — fresh full validation pending**.
Do not execute paid commands. Consolidated evidence and remaining approval step:
`backend/test-results/m45d-acceptance/REPORT.md`.


### Final corrected-tree acceptance - 2026-12-25

The user separately authorized exactly one guarded full run after the R1 deadline
correction. It passed **796 tests (749 baseline plus 47 new), 0 failed, 0 errors,
0 skipped, 1 existing Starlette warning in 2039.01 seconds**. Wrapper exit was 0;
its provisioning/test/schema/cleanup duration was 2085.8717119 seconds. No automatic
full-suite rerun was performed. The initial 790-case run above remains historical.

Ruff and Git diff checks passed; Alembic head remains **a31d8e20c647** and the full
post-test schema check detected no new upgrade operations. All 13 reviewed
corrected source/documentation hashes matched before and after that test run.
This final acceptance addendum is a subsequent documentation-only update.

The original persistent mock container was restored **running/healthy** with the
same container ID and volume; all 30 table counts/content fingerprints and approval
checks matched. Disposable validation containers were cleaned up. Normal and
persistent mock data were not modified.

The existing independent reviewer reconciled this new evidence with the original
review and R1 closure and issued **OVERALL APPROVE for offline functional
infrastructure**. No remaining confirmed functional blocker is asserted. Evidence:
`backend/test-results/m45d-acceptance/corrected-full/` and `reviewer-final.md`;
consolidated history: `backend/test-results/m45d-acceptance/REPORT.md`.

Paid execution remains unapproved. Exact model/schema/tokenizer/rate/project and
retention compatibility, actual billing/cancellation and native language quality
remain unverified. Fresh operator receipts and explicit paid-stage authorization
are still required. The historical intermittent expiry failure's cause remains
unknown; its passing unchanged regression does not establish a fix. No live
requests, actual credentials, WhatsApp sending or scheduling were enabled.
