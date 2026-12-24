# Milestone 4.5B — offline interactive chat simulator

Fictional data, mock AI and deterministic embeddings only. Results measure
application contracts, not real OpenAI, language comprehension or embedding
accuracy. Native review is pending. Milestone 4.5C is not implemented.

## Exact Windows PowerShell setup

Inject separate evaluation credentials through the approved credential manager /
process environment as described in [4.5A](m45a-evaluation-environment.md):
`BRISTO_EVAL_POSTGRES_PASSWORD`, `BRISTO_EVAL_ADMIN_DATABASE_URL`,
`BRISTO_EVAL_RUNTIME_DATABASE_URL`. Both URLs must target
`127.0.0.1:5545/bristo_m45_eval`, with distinct owner/runtime passwords. Never
reuse development credentials or edit private environment files. Cached image only.
From the repository root:

```powershell
$env:AI_PROVIDER = 'mock'
$env:AI_OPENAI_ENABLED = 'false'
$env:AI_OPENAI_SYNTHETIC_TRIAL = 'false'
$env:WHATSAPP_OUTBOUND_ENABLED = 'false'
$env:AI_SCHEDULING_ENABLED = 'false'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
docker compose -f compose.eval.yaml up -d --pull never
docker compose -f compose.eval.yaml ps
Set-Location backend
./.venv/Scripts/python.exe -m app.evaluation setup
./.venv/Scripts/python.exe -m app.evaluation import
./.venv/Scripts/python.exe -m app.evaluation import --approve-fictional
./.venv/Scripts/python.exe -m app.evaluation inspect
./.venv/Scripts/python.exe -m app.evaluation.simulator_cli manual --fictional-only
```

CLI validates external capabilities first, then enables conversation mode and LK
market only in its process. Startup requires an approved dataset; it never imports,
approves, publishes or renews evidence. All existing lifecycle protections apply.

## Manual mode

Use a Unicode-capable terminal/font. Each turn displays draft, detected/requested/
response language, intent, selected product/SKU/variant, retained state/preferences,
requirements, citations, clarification/handoff, mandatory review and eligibility,
duration, per-turn calls and cumulative accounting. Drafts are always UNSENT.

| Command | Action |
|---|---|
| `/start`, `/end` | Start a new fictional customer/conversation; close current conversation |
| `/reset` | Close as interrupted and start fresh customer/state |
| `/help`, `/history`, `/inspect` | Help, current local messages/drafts, persisted discovery/version |
| `/language si` | Queue explicit language for next turn (`en`, `si`, `ta`, `si-Latn`, `si-en`, `ta-en`) |
| `/semantic {JSON}` | Queue strict `ConversationUnderstanding` for next turn |
| `/fail timeout` | Inject one offline analysis failure; also `rate_limit` |
| `/report`, `/export` | Show metrics; export sanitized snapshots |
| `/exit`, EOF, Ctrl+C | Close any open conversation as interrupted and export |

Manual interpretation is a small disclosed rule mock (SKU, size, familiar English
family labels and selected topic words across scripts). Unknown phrasing clarifies.
The acceptance correction below makes this conservative at the whole-message
boundary: matching a SKU or keyword alone no longer authorizes a partial answer.
Operator interpretation can exercise the full existing semantic contract:

```text
/semantic {"language":"en","confidence":0.95,"explicit_language":null,"intent":"product_information","discovery":{"action":"refine","product_labels":[],"sku":null,"size_cm":28.0,"coating":null,"intended_use":null,"market":null,"constraints":null,"constraints_action":"add","requested_predicates":null,"requested_information":"price","evidence":[]}}
Actually, I want the 28 cm size. What is the price?
```

Only fictional text, 1–1000 characters without terminal escape controls, is allowed.
No real-person-data detector is claimed. Local DB and terminal retain fictional
input; exports omit it. Reset clears pending language/semantic/failure controls.

## Manual customer examples

Use `/start` and `/end` for independent journeys, or `/reset`. Keep follow-ups in
one conversation. Appropriate clarification/insufficient knowledge is expected
when no approved facts support the question.

1. `Hello`
2. `Nonstick frying pan warranty` — ambiguous family.
3. `24cm warranty` — size clarification.
4. `28cm price` — size correction.
5. `TEST-CF-26 specifications` — replacement.
6. `Compare TEST-NF-24 and TEST-CF-26`
7. `TEST-NF-24 price` — comparison selection.
8. `I need induction` — add requirement.
9. `Warranty` — retain requirement.
10. `Remove induction`
11. `Replace requirements dishwasher`
12. `Clear requirements`
13. `How do I cook?` — general approved guidance only.
14. `What is the delivery policy?`
15. `What is the returns policy?`
16. `Refund me` — action handoff.
17. `My pan is damaged; I have a complaint`
18. `I need a human staff member`
19. `What is the weather?` — unsupported topic.
20. `TEST-HP-16 warranty` — missing evidence.
21. `TEST-HP-18 warranty` — conflict excluded.
22. `TEST-HP-20 warranty` — withdrawn evidence excluded.
23. `TEST-NC-18 warranty` — expired evidence excluded.
24. `TEST-NF-24 clean`
25. `TEST-NF-24 වගකීම` — mixed; optionally `/language si`.
26. `TEST-NF-24 விலை` — mixed; optionally `/language ta`.
27. `Nonstick fry pan ekak price kiyada` — Singlish; clarify size.
28. `වගකීම` — Sinhala follow-up to selection.
29. `விலை` — Tamil follow-up to selection.
30. `Please answer in English; warranty`
31. `Thank you`

Failure continuity: `/language si`, select a product/warranty, `/fail timeout`,
submit `price`, then `28cm price`. Inspect state after each. Failure must preserve
committed language/state; the next new inbound message can recover. No existing
failed processing record is automatically replayed.

## Scripted mode and reports

```powershell
./.venv/Scripts/python.exe -m app.evaluation.simulator_cli scripted --fictional-only
```

All **19 journeys / 45 turns** run separately from manual mode. Semantic deltas are
scripted; expectations go only to the comparator, never the provider. The provider
uses approved retrieved facts; existing grounding, citation, expiry and review
services remain authoritative. Memory uses persisted discovery and inbound history.
Unsent drafts remain excluded from provider context. No outbound messages, outbox
rows or scheduling jobs are created. Eligibility is not staff authorization.
Eligibility is captured at processing time; a later customer turn or evidence
change can invalidate an older draft. History/export snapshots do not authorize
sending it or replace the application's fresh human-review checks.

The existing final evidence context requires a resolved product for non-cooking
factual answers. An operator `new_topic` delta clears selection; general delivery
facts then correctly fall back to insufficient knowledge. A delivery follow-up
with retained selection can answer. The simulator preserves this current contract.

Exports: `backend/test-results/m45b/m45b-<unique-id>.json` and `.csv`, created
exclusively without overwrites. Override with `--output-dir test-results/m45b/manual`.
JSON contains expectations/actual outcomes, assessed/matched denominators and
fractions, selected product, language/comparison/requirement continuity, canonical
citations and rendered factual completeness, correct/unnecessary/missed handoffs,
failures, incomplete/unstarted journeys, mean/p95 latency and accounting. CSV
contains per-turn expectations, checks, state and accounting. Corrected exports
also contain a `record_type=summary` row with the same run summary, planned
journeys and accounting as JSON and terminal summaries. Filter
`record_type=turn` when counting customer turns; a zero-turn stopped run still
has a summary row. Manual messages
without expectations have no accuracy score. Scores are mock contract agreement.
Open/reset conversations remain incomplete. Exports allowlist identifiers/enums,
closed-vocabulary requirements and metrics; messages, drafts, citation quotes,
free-form preference values and credentials are excluded.

## Controls and limitations

```powershell
./.venv/Scripts/python.exe -m app.evaluation.simulator_cli scripted --fictional-only --requests 500 --tokens 1000000 --retries 0 --seconds 3600 --turn-seconds 60 --spending-microusd 1000000 --microusd-per-token 1
```

Limits span the launch; reset cannot replenish them. Analysis/generation/embedding
attempts, failures and retries count. Retries default to zero (0–3 supported),
only on explicitly retryable adapter errors; no orchestration-job replay. Stopped
meters admit no further calls/messages. Accepted interrupted turns use normal
provider failure handling, without committing proposed discovery state.

Tokens are conservative UTF-8 byte estimates plus a 4,000-token output reservation
per analysis/generation call. Artificial micro-USD equals reserved tokens times
the configured artificial rate. These are not actual tokenization or pricing;
**actual paid cost is zero**. Deadline checks are cooperative before/after calls,
not cancellation of blocked DB/Python work. Existing connection timeouts remain.

## Validation, inventory and future prerequisites

New evaluation modules: `simulator.py`, `simulator_provider.py`,
`simulator_limits.py`, `simulator_reporting.py`, `simulator_cli.py`.
Tests: `tests/test_simulator.py` and appended integration cases in
`tests/test_evaluation_environment.py`; no original case/assertion removed.
The other changed files are `tests/run_m45b.py`, this document, the historical
4.5A document's cross-reference and the root README's simulator documentation link.

`tests/run_m45b.py` creates a disposable regression PostgreSQL on 5546, generated
process-only credentials and tmpfs data, then invokes unchanged 4.5A/PostgreSQL
guards and a separate evaluation instance on 5545. Its child `bristo_local` URL is
only the guard's sentinel; tests use `bristo_phase2_test` on the fresh server.
No normal credentials/database/container are used or started. Generated containers
are removed afterward. Occupied ports fail without replacement.

```powershell
$env:PYTEST_ADDOPTS = 'tests/test_evaluation_environment.py tests/test_simulator.py'
./.venv/Scripts/python.exe tests/run_m45b.py
Remove-Item Env:PYTEST_ADDOPTS -ErrorAction SilentlyContinue
./.venv/Scripts/python.exe tests/run_m45b.py
./.venv/Scripts/python.exe -m ruff check .
./.venv/Scripts/python.exe -m alembic heads
git diff --check
```

Use approved Windows context after temp-directory/Docker denial; never change
permissions/guards or skip tests. Retained validation evidence:
`backend/test-results/m45b/`. Initial unit attempt: 25 passed, one sandbox temp-dir
setup error. Original-wrapper attempt: stopped before collection because normal
PostgreSQL was stopped; it remains untouched. The disposable wrapper addresses
this environment dependency. No migration or core business logic is changed.

The initial isolated focused group passed 75 cases in 417.10 seconds. A subsequent
37-case affected run (after telemetry/CLI additions) passed 36 and failed the new
terminal fixture's delivery-answer assertion: it had explicitly cleared product
selection using `new_topic`. Code tracing confirmed the existing final product
scope requirement above. The new fixture now separately verifies a selected-product
follow-up answer and the protected fallback after topic clearing. No existing test
assertion or application restriction was weakened. That failed log is retained.

A second affected run passed 36 cases and failed only the new failure-injection
assertion: the simulator passed command alias `rate_limit` to an application that
recognizes `rate_limited`, correctly normalizing the unknown code to
`provider_failure`. The simulator adapter now maps the alias to the established
code. Application error handling is unchanged. Both failed logs remain retained;
each rerun followed an identified fixture or adapter correction.

Final affected terminal/CLI validation passed **3 cases in 118.53 seconds**
(48 unrelated cases deselected), with zero failures/errors/skips/warnings. It
includes actual subprocess launches for manual Unicode input/output and all 19
scripted journeys / 45 turns. The disposable regression database then upgraded
through unchanged migrations to `a31d8e20c647`; explicit current/check reported
that head and no schema drift. Ruff and `git diff --check` passed before the full
run. The complete collection is **608**: all 571 original cases plus
37 simulator cases (26 pure tests and 11 integration/CLI cases). Pre-run source
fingerprints are retained for post-run verification.

The one uninterrupted guarded full run completed with **607 passed, 1 failed,
0 errors, 0 skipped and 1 existing Starlette deprecation warning in 3022.71
seconds**. All 37 new simulator cases passed and every original 571 case was
preserved. The sole failure was the unchanged
`test_runtime_permissions_and_startup`: fresh PostgreSQL inherited PUBLIC
TEMPORARY privilege because the new disposable wrapper omitted the existing
provisioning baseline. The wrapper now creates only its disposable
`bristo_phase2_test` and applies the same PUBLIC CREATE/TEMPORARY and public-schema
CREATE revocations as existing provisioning. Startup asserts these restrictions.
No application code, permission expectation or existing assertion was changed.
This was a confirmed medium-severity test-environment isolation defect: runtime
could create temporary tables contrary to its expected baseline, confined to
disposable data. Restoring the existing revocations and asserting them at startup
remediated it. It was not a normal/production database finding or a security audit.

Following that specific correction, the entire existing outbound test group and
simulator pure tests passed: **55 passed, 0 failed/errors/skipped, 1 existing
warning in 40.39 seconds**, including the originally failing permissions case.
The unchanged migration chain reached **a31d8e20c647**, and explicit schema check
reported **No new upgrade operations detected**. All **608 distinct cases** have
therefore passed across the full run and this focused validation. At that checkpoint,
there was **not** one clean uninterrupted full-suite result. After reviewing the concrete correction
and 55 passing affected tests, the user explicitly authorized one additional
guarded full-suite run, separately logged as `full-suite-final.log`.
It passed **608 cases, 0 failed, 0 errors, 0 skipped and 1 existing warning in
2697.67 seconds (44:57)**, uninterrupted. The runtime-permissions case passed.
Comparison of node IDs confirms all original 571 plus exactly 37 additions.
All 102 application/migration/test source fingerprints matched before and after
that final run. All 13 original definitions in the evaluation test module are
AST-identical to the committed 4.5A version. Final Ruff and `git diff --check`
passed. The post-suite unchanged migration chain reached `a31d8e20c647` and
reported no schema drift; existing populated migration round trips passed.
Both generated validation containers were removed. The normal PostgreSQL
container remained stopped and untouched. No normal database/private settings
or existing Windows permissions were changed.

The original pre-correction source fingerprint comparison confirms that only
`tests/run_m45b.py` changed after the first full run;
application, migration and other test code remained unchanged.

The final scripted CLI report (`scripted-report-final.json` / `.csv`) contains all
19 complete journeys and 45 turns with zero mismatches/failures. Mock contract
agreement: product selection 22/22 assessed, language/state/review 45/45,
evidence coverage and factual completeness 27/27, and handoffs 7 correct with zero
unnecessary/missed. Mean local processing latency was 0.618 seconds, p95 0.813
seconds; these are mock/isolated-DB measurements, not real-provider latency.
Counters: 45 analysis, 27 generation, 29 embedding attempts; 332,416 reserved
estimated tokens and simulated micro-USD at the artificial default rate, zero
actual paid cost. No model-accuracy or native-language-quality claim is made.
The first run's report is also retained as `scripted-report.json` / `.csv`.
Head remains `a31d8e20c647`. Historical unexplained 4.4 expiry failure remains
uncertainty; no claim of fixing it is made here.

At that implementation checkpoint, no remaining blocker had been observed.
The subsequent independent review identified the two acceptance defects recorded
below; the 608-case green run did not cover them. Limited manual rules, unsent-draft context,
estimated accounting, cooperative deadlines and pending native review remain
explicit limitations; they do not establish real-provider readiness.

4.5C requires independent acceptance, native review, separate real-provider
authorization, model/embedding compatibility, actual tokenization/pricing and
hard live request/deadline controls. No live capabilities or review exceptions
are implemented. No security audit is claimed.

## Focused 4.5B acceptance corrections

The independent review reproduced two medium functional defects: confident partial
manual interpretation and loss of all planned-work counts when the deadline stopped
scripted evaluation before its first conversation. Its evidence remains under
`backend/test-results/m45b-acceptance/`; this correction retains it unchanged.
Pre-correction reproduction is recorded in
`backend/test-results/m45b-corrections/before.json`, alongside the earlier actual
orchestration observations. All four reported manual inputs still gave 0.95
confidence before correction, and pre-first-journey reporting showed zero
unstarted journeys.

### Corrected manual contract

`simulator_provider.py` now checks the complete bounded manual form before handing
it to existing orchestration. It checks explicit size numbers outside SKU text,
multiple sizes, multiple exact identities, named family and coating consistency
against the versioned fictional catalogue. Contradictory or ambiguous selection
clarifies; it does not silently pick the first identity or size. Comparisons retain
their existing two-subject form. Consistent SKU plus matching size/coating is allowed.

Explicit `remove`, `without`, `no longer`, `don't need/want` and `do not need/want`
remove the named requirement instead of adding it. Mixed addition/removal, double
negation, negative product attributes or unsupported operations clarify without
changing committed requirements. Existing add, replace and clear forms remain.
Removal means revoking a positive requirement; it does not invent an unsupported
negative-compatibility requirement or request an out-of-scope compatibility fact
after removing that requirement.

Supported explicit size/coating specification predicates are carried into
`requested_predicates`, within the existing three-predicate bound. Induction and
dishwasher requirements retain the established requirement/coverage workflow;
an imperative requirement change is not reinterpreted as a new predicate-only query.
Generic `specifications` retains its existing contract. Unsupported modifiers such
as oven temperature or weight, extra unknown words and multiple question topics
clarify instead of answering size or only the first requested topic. This is a
small explicit vocabulary, not natural-language inference. Unknown wording can
therefore clarify even when a human understands it. `/semantic` and all scripted
semantic fixtures bypass the manual parser and retain the full existing contract.

An uncertain interpretation uses the existing low-confidence clarification path:
no product/requirement/language state proposal is committed, no retrieval or
composition call occurs, and mandatory review remains required. A requested
language can still select the clarification rendering; this is not a committed
preference change. The original 31 examples remain the supported manual vocabulary,
with their previously documented conversation setup and possible handoffs.

### Corrected planned-work contract

`Simulator.scripted()` registers all 19 versioned journeys and 45 expected turns
before any admission/deadline check. Each planned journey retains unstarted, open,
complete or incomplete status and its conversation reference/processed turn count.
A stop before startup leaves 19 unstarted; between journeys leaves completed work
and the remaining unstarted work; a stop during a conversation leaves that journey
incomplete and later ones unstarted. No fake processing record is created. The
same launch cannot register a second scripted plan; use a fresh launch instead.

Reports expose planned/completed/incomplete/unstarted scripted totals and stable
meter stop reasons: run deadline, turn deadline, request limit, token limit or
simulated spending limit. JSON, CSV summary rows and terminal summaries use the
same reporter. No deadline or request admission rule is relaxed. Cooperative
deadlines remain a documented limitation, not hard cancellation of blocked work.

Correction scope: the manual provider, simulator planning, meter stop-reason
metadata, reporter, permanent unit/integration regressions and this document.
Core application business services, evidence lifecycle, migrations, explicit
semantic contracts, private settings and normal databases remain unchanged.

Validation is complete. Focused tests preceded one guarded full-suite run,
preserving all 608 previous cases. New permanent coverage includes contradictory
SKU/size/family/coating inputs, unknown specifications and multi-topic requests,
negation/removal, complete specification predicates, all 31 manual examples,
explicit semantic input, real-runtime state preservation and deadline boundaries.
Evidence is retained under `backend/test-results/m45b-corrections/`.

Correction validation history (overlapping executions are not distinct coverage):

- First focused run: **127 passed, 3 failed in 524.99 seconds**, no errors/skips/
  warnings. The failures exposed the adapter incorrectly requesting a compatibility
  predicate after removing the requirement that made that predicate applicable.
  The existing application correctly rejected that request. The adapter was
  corrected; no core coverage check or existing assertion was changed.
- Affected rerun: **89 passed, 1 failed, 40 deselected in 287.13 seconds**. Its
  remaining failure was the new 31-example control detecting a requirement edit
  interpreted as a predicate-only question. The adapter now keeps imperative
  requirement changes on their original coverage path, while explicit size/coating
  specification questions carry their complete predicates.
- Final affected run: **90 passed, 40 deselected in 262.62 seconds**, zero failures,
  errors, skips or warnings. All 31 documented manual examples, all 19 scripted
  journeys / 45 turns, unchanged simulator tests and new acceptance cases passed.
  Disposable-database Alembic upgrade/current/check passed at `a31d8e20c647` with
  no schema drift. Ruff and `git diff --check` passed.

The new permanent inventory is **53 cases**: 39 unit cases in
`tests/test_simulator_corrections.py` and 14 real-runtime integration cases appended
to `tests/test_evaluation_environment.py`. No original test/assertion is removed.
The complete collection is **661** (all original 608 plus 53). One uninterrupted
guarded full run passed **661 cases in 2786.55 seconds (46:26)**, with **0 failed,
0 errors, 0 skipped and 1 existing Starlette/httpx deprecation warning**. All 103
application/migration/test source fingerprints matched before and after the run.
Comparison of full-suite case IDs confirms all 608 previous cases remain passing,
with exactly 53 additions and none missing. The five
modified existing source files are the four evaluation modules named above and
the evaluation test module; earlier core services and migrations remain unchanged.

Additional final validation:

- All 31 documented manual examples passed with their existing setup and original
  expected outcomes. Typed contradictions and unsupported details clarified without
  changing committed state; negation removed rather than added a requirement.
- The actual scripted CLI completed all **19 planned journeys / 45 turns**, with
  no failures, mismatches, incomplete or unstarted journeys. Existing product
  selection 22/22, evidence/factual completeness 27/27, language/state/review 45/45
  and seven correct handoffs remained unchanged. Actual paid cost remained zero.
- Real-runtime deadline probes report: before startup, 0 complete / 0 incomplete /
  19 unstarted with zero calls; between journeys, 1 / 0 / 18; during a conversation,
  0 / 1 / 18. All show the stable `run_deadline` reason. JSON and CSV summary rows
  match the shared terminal summary data; turn rows match the JSON turn records.
- Existing synthetic trial normal completion, timeout and rate-limit cases passed.
  All 12 relevant migration/preservation cases passed, including populated round
  trips and audit downgrade refusal. Post-suite upgrade/current/check reports
  `a31d8e20c647` and **No new upgrade operations detected**. No migration introduced.
- Final Ruff and `git diff --check` passed. Both disposable database containers
  were removed; normal PostgreSQL remained stopped and untouched. No normal data,
  private settings, live providers, sends or scheduling were modified/enabled.

Review evidence: `full-suite.log`, `coverage-verification.json`,
`full-source-hashes.json`, `schema-check.log`, `scripted-report.json` / `.csv`,
`deadline-before`, `deadline-between`, `deadline-during` JSON/CSV pairs and
`report-verification.json` under `backend/test-results/m45b-corrections/`.
All preceding failed focused logs remain retained; no failed result is relabelled
as passing. Only one complete full suite was run for this focused correction.

Final independent acceptance result: **APPROVE**. Milestone 4.5B is independently
approved within its agreed offline scope. The review verified **661 regression
tests passed** and independently reran **39 focused tests, all passing**. Both
confirmed defects—conservative manual interpretation and planned-work reporting—
are resolved, with no remaining blocking defect identified. Independent review
evidence is retained in
`backend/test-results/m45b-correction-acceptance/REPORT.md`. The review did not
repeat the full suite.

Remaining limitations are the explicit manual
vocabulary, clarification of unsupported combinations, simulated token/spend
accounting, cooperative deadlines, unsent-draft context and pending native review.
CSV consumers must filter `record_type=turn` for turn-only analyses. No real-model
quality, security audit, historical 4.4 expiry root-cause resolution or 4.5C
readiness/authorization is claimed.

## Post-acceptance manual continuity correction

Manual evaluation subsequently exposed two uncovered transitions: a size-only
reply after a price/warranty clarification, and a language-only change while that
clarification was pending. The manual adapter supplied the fixture helper's
default `general` topic for messages that did not ask a new question. The shared
merger treated that as an explicit replacement, and retrieval correctly searched
the wrong resulting topic. No approved fact or eligibility rule was at fault.

The incoming discovery contract now distinguishes `requested_information=null`
(also accepted when omitted) from explicit `general`. The shared merge resolves
omission against the active request and exact predicates, while stored discovery
state remains concrete and subject to the same database validation. Product/size
corrections and requirement-only/language-only edits retain the goal. Explicit
new topics, greeting/closing and previously closed conversations reset it; a
conversation reset starts without inherited state. Explicit `general` is still
general, not a signal to revive an earlier price/warranty request. Unchanged
information/language preferences retain their existing provenance.

The deterministic simulator topic vector now uses that same resolved request;
a size-only warranty reply therefore embeds for warranty rather than defaulting
to product information. No factual answer is hardcoded. All prices, warranty
periods and conditions still come from eligible approved evidence. Scripted
fixtures keep their explicit existing topics. The OpenAI adapter's contract
instructions describe the nullable semantics, but no real provider is enabled
or evaluated by this correction.

Examples within one fictional conversation:

```text
/start
Nonstick frying pan price
24cm
28cm
Please answer in English
warranty
/reset
Nonstick fry pan ekak price kiyada
Please answer in English
24cm
/end
```

The price clarification resolves to TEST-NF-24 and approved LKR 3,850; its warranty
is 12 months with all approved conditions. General information is not a promise
that richer specifications exist. Unknown/contradictory input still clarifies
without committing a replacement goal. Review and handoff requirements remain.

Focused validation is complete. Three automated pre-implementation cases failed,
reproducing both reported defects (price, warranty and language-only flows) in
80.43 seconds. There are 37 new permanent cases: 23 contract/adapter/merge unit
cases and 14 isolated integration cases. The unit run passed 23 in 2.77 seconds.
The affected six-module run recorded 280 passed, one failed and one warning in
1395.28 seconds. Its sole failure was the existing manual-example control's old
expectation that requirement-only edits discard the price/warranty topic.
That control now expects the retained topic and asserts the approved price,
compatibility and warranty citations. Two expected outcomes changed; the factual
checks were strengthened. The final focused run passed 38 cases, with 64
deselected, in 147.00 seconds, including all 31 documented manual examples.
Across those runs all 281 distinct affected cases passed; this is not a claim
of one uninterrupted clean 281-case run. Ruff and Git diff checks passed. The
migration head remains `a31d8e20c647`; the guarded runner reported no schema drift.

The persistent evaluation container occupied the documented fixed test port, so
the initial guarded attempt refused it without touching data. The user authorized
a temporary stop/restart of that container; only disposable PostgreSQL fixtures
were used for reproduction and validation. The original container was restarted
and verified healthy with its unchanged ID and named volume. No persistent
evaluation data was imported, retired or reset. Evidence is retained under
`backend/test-results/manual-continuity/`.

The shared incoming contract and discovery merger are production-facing changes;
stored schema, factual grounding, mandatory review and eligibility protections
are unchanged. Real-provider interpretation remains unevaluated and the manual
mock retains its documented vocabulary limits.

After focused validation, the user authorized exactly one guarded full run. On
2026-12-24 (Asia/Colombo), it collected and passed all **698 cases** (the previous
661 plus 37 new cases), with **0 failures, 0 errors, 0 skipped and 1 warning**,
in **1965.91 seconds (32:45)**. The guarded command took 2002.28 seconds including
setup, post-test schema checks and disposable cleanup; the persistent restart
followed in its `finally` block. No repeat full run was performed. The warning
was Starlette TestClient's `httpx` deprecation; dependency changes are outside this
correction. Final Ruff and Git diff checks passed; Alembic head is
`a31d8e20c647` and the disposable schema check found no upgrade operations.

The persistent evaluation container was restored healthy with its original ID
and named volume. Read-only before/after counts and row fingerprints matched for
all 30 public tables, including 15 variants, 60 publications, 247 review events,
6 conversations and 27 messages. No invalid publication approval was found.
The original container was never recreated or reconfigured, preserving its
credentials; no persistent evaluation data was changed by the tests. Docker
Desktop initially required starting, before this single suite began. Normal
development containers were not started by this validation.

The historical `document-eligibility` expiry regression passed in this run;
its earlier intermittent failure's root cause is still not established. This
validation does not claim to resolve that historical uncertainty or evaluate
real providers. Independent acceptance review of the continuity correction is
the remaining next step; no Milestone 4.5C work is authorized.
