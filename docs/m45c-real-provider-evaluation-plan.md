# Milestone 4.5C — controlled real-provider evaluation plan

Status: **architecture approved; offline implementation completed; paid execution
remains unapproved**. Implementation and operator instructions are in
[m45c-offline-evaluation.md](m45c-offline-evaluation.md). The assessment below is
the original planning record, not a claim that its proposed paid stages ran.
Offline capacity validation corrected the combined default to 400 attempts and
4,000,000 tokens; the original stage table is historical. See the implementation
guide for the arithmetic and remaining paid-readiness prerequisites.
Branch inspected: `feature/ai-conversation-engine`. Baseline: accepted 4.5B plus
manual continuity corrections; reported 698 passing regressions. This assessment
read implementation and official API documentation. It did not run tests, contact
the OpenAI API, inspect credentials, connect to a database or change application
source. Only this plan was added. Public documentation requests are not inference
requests. No OpenAI capability, WhatsApp outbound or scheduling was enabled.

The user reports the persistent fictional environment has 15 variants and 61
indexed chunks. Treat these as its current inventory, not permission to clone its
conversation records or modify it. Historical acceptance evidence remains under
`backend/test-results/manual-continuity/` and `manual-continuity-acceptance/`.

## 1. Recommended decision

Build a separate, foreground evaluation runner and a new local PostgreSQL instance
for `bristo_m45c_eval`. Reuse the real OpenAI adapters and ordinary conversation
engine, not the mock simulator's interpretation shortcuts. Load versioned fictional
source files into the new database through existing approval/index/publication
services. Keep `bristo_m45_eval`, the normal database, disposable regression
databases and their credentials unchanged.

Implement and independently review all isolation/accounting controls offline
first. Separately approve an exact model, rate card, request manifest and dollar
ceiling before the first paid request. Start with a tiny compatibility check,
then index the corpus, then run eight smoke turns. Expand only after reviewing
the results. This is evaluation readiness, not production deployment readiness.

## 2. Existing implementation and reuse assessment

Paths below are relative to the repository root.

| Component | Reusable behavior | Gap for real evaluation |
| --- | --- | --- |
| `backend/app/integrations/openai_ai.py` | Direct HTTPS Responses adapter; strict structured schemas; discovery and canonical-fact composition; `store=false`; model selection; embedding adapter; bounded per-request retries/timeouts; refusal/error handling. | No run-wide paid budget or attempt ledger; retry attempts are hidden from an outer simulator meter; cache/reasoning details and response metadata are not fully retained; selected model compatibility has not been live-tested. |
| `backend/app/integrations/conversation.py` | Nullable incoming information requests, concrete state, bounded preferences and canonical claims. | Validate the exact generated schema against the selected hosted model; preserve required nullable fields and business validators. |
| `backend/app/services/ai_orchestration.py`, `conversation_discovery.py` | Ownership, state merging, product clarification/corrections, continuity, intent routing, transactional finalization and review eligibility. | Inject real evaluation dependencies through a narrowly scoped runner; do not create a parallel conversation engine. |
| `backend/app/services/knowledge_retrieval.py` | Real embedding interface; pgvector ranking; product/market/language/kind scope; canonical fallback; content/model checks and locked eligibility rechecks; explicit approved-only indexing. | A real, model-consistent corpus must exist before queries; mock threshold performance does not establish real recall. Index usage is currently discarded by `index_document`, so transport accounting must cover it. |
| `backend/app/services/fact_grounding.py`, `evidence_context.py`, lifecycle services | Validate claims, conditions, subjects and requested coverage; independently render facts; recheck expiry/publication/ownership; preserve mandatory human review. | No relaxation is needed. Capture model proposal versus accepted/rendered result separately for evaluation. |
| `backend/app/models/vector.py` | Fixed 1536-dimensional validation and pgvector binding. | Restricts initial embedding configuration to 1536 dimensions; reject other widths rather than silently truncating. |
| `backend/app/evaluation/config.py`, `environment.py` | Strong mock-only gate, separate credentials, database identity checks, existing migration/provisioning procedures. | Hardcoded `bristo_m45_eval`/5545 and `require_offline` intentionally reject real operation; introduce a separate real-evaluation profile, retaining old checks verbatim in effect. |
| `backend/app/evaluation/dataset.py`, `knowledge.py` | Repeatable fictional source loading; explicit fixture approval; immutable history; interrupted-import recovery; negative evidence scenarios. | Importer hardcodes mock indexing and publication. New preparation must stop at approved, index with the authorized embedding provider, then publish through supported transitions. Never overwrite published vectors. |
| `backend/app/evaluation/simulator.py`, `simulator_provider.py` | Start/reset/end, fictional inbound messages, history, draft-only output, inspection and state reporting. | Constructor/turns require offline mode; turns use `interpret`, `FactProvider` and topic-keyed deterministic vectors; scripted journeys inject expected semantics. These must not feed the real-provider measurement path. |
| `backend/app/evaluation/simulator_limits.py` | Illustrates admission checks, immutable limits and stop reporting. | Byte/4 token estimates and fixed per-token simulated spend are not paid-usage limits; wrapper and HTTP retries can multiply; deadlines are cooperative. Do not relabel this meter as real billing. |
| `backend/app/evaluation/benchmarks.py`, `simulator_reporting.py` | Canonical expectations, 19 journeys/45 turns, planned/unstarted counts, JSON/CSV sanitization and existing state checks. | Real runner must use raw messages only; report actual provider/embedding identifiers, usage, attempt counts, costs and failure causes; current report is explicitly labeled offline mock. Native review is still pending. |

### What “grounded generation” means in this architecture

OpenAI analyzes the customer message and proposes structured canonical claims.
The server validates those claims against eligible evidence and produces the
customer-visible factual wording using `render_fact`. Greetings and fallbacks
also have server-owned behavior. Thus 4.5C measures real understanding, evidence
retrieval and claim selection, plus the quality of the final rendered experience.
It does not measure unrestricted model-written customer prose or prove that the
model independently translates every final sentence. Free-form generation would
be a different behavior contract and is not proposed here.

## 3. Isolated environment and data lifecycle

Proposed new resources, not created by this assessment:

| Resource | Proposed value / rule |
| --- | --- |
| Compose project | `bristo-m45c-real-eval`, separate compose file and named volume |
| Database / bind | `bristo_m45c_eval`, loopback `127.0.0.1:5547`; refuse an occupied port |
| Owner / runtime | Separate new owner `bristo_m45c_owner`; existing expected runtime role name `bristo_runtime` on this separate server with a new password. Never share either password with other environments. |
| Settings namespace | `BRISTO_REAL_EVAL_*`, `env_file=None`; no fallback to normal `DATABASE_URL` or private `.env` |
| Source | Checked-in fictional catalogue, canonical knowledge and journey files at a recorded commit/digest; no dump/copy of the persistent mock database |
| Migration | Existing Alembic chain, baseline head `a31d8e20c647`; no schema change anticipated for vectors |
| Execution | Explicit foreground CLI only; no queue polling loop, automatic scheduling or outbound delivery |
| Export | A new run-specific local result directory; no reuse of mock reports |

Validate database name, loopback host, port, roles, separate credentials and dataset
marker on every entry point and before paid work. Do not broadly parameterize the
existing offline gate to accept arbitrary database URLs. A typed real-evaluation
profile must reject the mock database, normal development/production targets,
ambiguous URLs and mixed profiles. Provision equivalent established runtime grants
and database CREATE/TEMP restrictions. Retain normal startup checks.

`process_message` currently reads cached `get_settings()`, whose default Settings
loads `.env`. The real runner must construct an explicit `Settings(_env_file=None)`
from its validated profile and supply it through a narrow optional settings seam
with unchanged default behavior for existing callers. Audit the invoked path for
other global settings reads. Do not monkeypatch global settings or rely on exported
flags to conceal private-file fallback. Test both explicit evaluation settings and
unchanged ordinary callers. Dataset provisioning must likewise use validated
evaluation URLs, not the normal `provision_runtime` command's environment fallback.

Use two credential scopes: an offline administrative preparation process holding
the owner credential, and a chat process with only the runtime database credential
and restricted OpenAI project key. Paid indexing is a distinct explicit operator
operation; chat must not gain owner/index/publication rights. Close owner engines
before interactive evaluation. Do not persist a key in a database record.

Lifecycle sequence:

1. Create only the new instance/volume, migrate and verify drift. Refuse to reuse
   an unrecognized nonempty database. Record server/dataset identity and digest.
2. Import all 15 fictional variants and 63 knowledge specifications from source;
   record actual document/revision/chunk counts rather than assuming all 63 are
   retrievable. Preserve deliberately missing/conflicting/withdrawn/expired cases.
3. Explicit fictional approval establishes canonical content; never auto-approve
   model output. Label approval as evaluation-only, not real business approval.
4. With separate paid authorization, index approved revisions, validate vectors,
   then publish eligible revisions. Report actual indexed and eligible counts.
5. Build and approve a dataset readiness manifest: bundle digest, catalogue
   identity, lifecycle statuses, embedding profile, vector count, validity windows
   and known negative scenarios. Freeze it for a comparison batch.
6. Inspect and retire through lifecycle services. After report retention approval,
   remove only the explicitly named 4.5C instance/volume with identity confirmation;
   do not prune volumes or touch the mock environment. No automatic data deletion.

Expired evidence needs special care: the current fixture uses a short expiry
window and remote indexing can exceed it. Never extend an existing deadline or
publish an expired revision. On an interrupted *unpublished* attempt use the
existing bounded fresh-revision recovery pattern, retaining historical approval
and expiry. If the negative published-then-expired scenario cannot be constructed
within its approved window, report setup incomplete. A versioned evaluation-only
fixture timing policy or reuse of an already obtained matching real vector for
the same approved content can be designed and tested before execution; neither
permits renewing a previously published expired revision. Charge all retries or
recovery indexing to the same approved budget and bound recovery attempts.

## 4. Model and API compatibility

The existing adapter targets Responses with strict `text.format` JSON Schema and
`max_output_tokens`, and Embeddings with an explicit dimension. Do not introduce
tools, provider-side conversations, files, web search, hosted vector stores,
background inference or external agents.

Official documentation was checked during this assessment. The current
[GPT-6.1 Terra model page](https://developers.openai.com/api/docs/models/gpt-6.1-terra)
lists Responses, Structured Outputs, text generation and configurable reasoning;
it is a candidate for a single initial understanding/composition model. Its listed
Standard short-context rates are $1/M input tokens and $5/M output tokens. These
are planning references, not an authorized model choice or guaranteed future bill.
Use no tools or optional caching features. Check any cache-write fees or other
model-specific charges before locking the rate card.

Do not blindly copy older examples: the inspected
[GPT-4.1 mini page](https://developers.openai.com/api/docs/models/gpt-4.1-mini)
marks it deprecated and the
[GPT-5 mini page](https://developers.openai.com/api/docs/models/gpt-5-mini)
marks it shut down. Select an account-accessible maintained model at implementation
time. Do not silently substitute models when access fails. Prefer a pinned
snapshot if one is offered; otherwise record the requested alias, returned model,
timestamp and any exposed version metadata, acknowledging weaker repeatability.

Before enabling inference, freeze a capability manifest: allowed model IDs,
endpoint, supported schema features, output cap, supported reasoning settings,
tokenizer/version, rate card/version and effective date. Set the lowest supported
reasoning effort appropriate for the schema tasks (candidate supports `none`);
test exact parameter support. Do not send unsupported temperature/seed options
or assume deterministic outputs. Existing adapter would need explicit optional
model-profile parameters rather than changing global defaults for other callers.

[Structured Outputs documentation](https://developers.openai.com/api/docs/guides/structured-outputs)
supports the chosen structured approach, but schema compliance does not prove
business correctness. Validate required nullable discovery fields, bounded arrays,
enums, fact objects, refusals and incomplete responses. An invalid schema response
is a compatibility failure; never remove constraints just to obtain an answer.

## 5. Real embeddings and model-consistent retrieval

Initial recommendation: `text-embedding-3-small`, explicit **1536** dimensions.
The [embedding guide](https://developers.openai.com/api/docs/guides/embeddings)
documents 1536 as its default and supports explicit dimension selection.
The existing fixed-width schema therefore needs no dimensional migration.
Current [small-model pricing](https://developers.openai.com/api/docs/models/text-embedding-3-small)
is $0.02/M input tokens. If multilingual recall is insufficient, a separately
approved comparison can use `text-embedding-3-large` with **1536 explicitly set**,
not its default 3072; its [listed rate](https://developers.openai.com/api/docs/models/text-embedding-3-large)
is $0.13/M input tokens. No automatic upgrade or additional paid comparison.

Plan the following safeguards:

- Real vectors only for this corpus and query path. Never label deterministic
  fixture vectors as OpenAI vectors, reuse them, truncate large vectors or compare
  vectors from different models/spaces.
- Reuse `OpenAIEmbeddingProvider`, `validate_vector`, `index_document` and existing
  immutable content checks. Preserve 4000-character adapter and bounded-chunk
  restrictions and enforce provider token limits before sending.
- Retain chunk content hash and exact provider model label. Add a run-level profile
  digest covering model, dimension, tokenizer and preprocessing; verify every
  queried chunk matches it. Prefer one profile per isolated dataset instance.
  Existing `embedding_model` equality alone does not identify every preprocessing
  or dimensional choice.
- Index approved content first and publish afterward. Current `index_document`
  rejects published revisions, so never import-and-publish with fake vectors then
  overwrite them. Rebuild a fresh isolated corpus for a new embedding profile.
- Journal each successful real vector by approved content hash/profile for bounded
  interrupted-index recovery; verify approval/content again before DB attachment.
  A cache hit is not an API call; cache misses and uncertain calls still count.
- Search queries come from actual customer input. Retain existing topic, variant,
  market, language, publication and freshness filters. Do not use benchmark topics
  to select fake embedding vectors. English canonical fallback remains available
  only when usable approved facts satisfy the requested coverage.
- Start with the existing 0.75 score threshold. Measure real Recall@3 and misses;
  never lower it automatically. If calibration is needed, use a labeled calibration
  split and separate held-out split, document the proposed configuration change
  and obtain approval. Grounding and expiry requirements are never calibration
  variables. Report lexical-assisted retrieval separately from vector relevance.
- Cache identical query vectors within a run/profile to avoid repeated paid calls
  across variant/language scopes, but do not cache evidence eligibility decisions.
  Existing retrieval may request up to four embeddings for two variants and two
  language scopes; account for all attempts even without that optimization.

## 6. Proposed runner architecture and invariants

```mermaid
flowchart TD
    A[Approved fictional run manifest] --> B[Real-evaluation CLI and identity gates]
    B --> C[Durable limits and attempt ledger]
    C --> D[Existing OpenAI understanding adapter]
    D --> E[Existing discovery merge and product resolution]
    E --> F[Eligible pgvector retrieval with real embeddings]
    F --> G[Existing OpenAI canonical-claim composition]
    G --> H[Grounding and transactional finalization]
    H --> I[Unsent draft and mandatory human review]
    I --> J[Sanitized metrics and human review report]
```

The ledger wraps **each HTTP attempt**, including indexing, query embeddings,
analysis, composition and retries. It operates independently of the conversation
transaction, so rollback cannot erase paid usage. Preserve existing ownership and
transaction behavior in `process_message` and worker-related services.

Real interactive mode submits raw manually entered fictional messages through
`OpenAIProvider.analyze`. Real scripted mode reuses journey text and canonical
expectations but never calls `understanding(turn, ...)` or passes expected deltas,
intent, SKU or response language to the provider. A customer's language-switch
message must be interpreted by the model, not supplied as a gold argument.
Expected answers are evaluator-only data. Keep oracle-injection mode confined to
the existing offline suite with its existing label.

Retain start/reset/end/history/inspect semantics and unsent-draft context. Clearly
tell the provider and operator that earlier simulator drafts were unsent; do not
fabricate delivered messages to help continuity. Runtime/provider failures must
retain committed language and state under the established engine policy.

Mandatory invariants: no unsupported factual answer; no expired/withdrawn evidence;
canonical fact/condition fidelity; provenance ownership; review required for every
draft; no delivery record, WhatsApp enqueue or automatic follow-up job. A handoff
decision does not mean a staff member was contacted. On a guard failure, stop
external work before attempting a fallback connection to another environment.

## 7. Request, token, retry, cost and deadline controls

Use a new paid-evaluation ledger, not the simulated 4.5B meter. Keep the latter's
existing report contract unchanged. Store integer micro-USD accounting and a
versioned price manifest; round reservations upward.

Admission before every attempt:

1. Validate run authorization, exact database/dataset, permitted model/profile and
   disabled outbound/scheduling flags. No private-settings fallback.
2. Check global and turn deadlines, attempts, input/output tokens, embedding tokens
   and monetary ceiling. Concurrency is **one** initially; one lock prevents two
   processes spending the same authorization.
3. Tokenize the full serialized request context, catalogue, sources, instructions
   and schema with a supported model tokenizer and documented overhead margin.
   Reject unknown model accounting. Byte/4 is not a safe Sinhala/Tamil estimate.
   If only an independently verified conservative upper bound is available, use
   that instead; do not guess. Reserve the complete output cap, including any
   billable reasoning tokens within the model's documented limit.
4. Persist reservation and attempt ID **before sending**. Charge every attempt,
   including failed/partial calls and indexing. On success reconcile from provider
   usage; never release an ambiguous timeout/disconnect reservation automatically.
   Missing usage is “unknown”, not zero. Stop further calls if reconciliation is
   impossible or exceeds the approved rate envelope.
5. Classify actual usage: uncached/cached input, output and reasoning details where
   exposed, embedding input, retries and unknown reservations. Avoid double-counting
   reasoning included in output totals. Reconcile estimated USD with project billing
   later; do not label local estimates as a final invoice.

Default retries: **zero**, `ai_max_attempts=1`, no outer retry loop and no worker
re-execution of paid attempts. A later approved retry policy may allow one global
retry for retryable failures, fully reserved against the same caps; no retries for
auth/schema errors, no nested retry multiplication, no “retry until green”.

Suggested per-attempt ceilings: 16,384 total input tokens for Responses, at most
4096 output tokens, 8192 embedding input tokens subject to actual model limits,
20 seconds total attempt deadline and 5 seconds connect timeout. Preserve existing
stricter character limits. These are upper ceilings, not targets. Perform exact
payload preflight; catalogue/schema growth must not silently truncate the request.

HTTP connect/read timeouts alone are not an end-to-end deadline. Add a monotonic
attempt/turn/run deadline controller, bound response size and retry sleeps, and
cancel/close the request at the remaining deadline. If a foreground request cannot
be reliably interrupted, isolate the run in a supervised process. Cancelling locally
does not prove the provider stopped billing: retain the reservation and stop.
Always finish report writing and close DB resources without making another API call.

Use a dedicated OpenAI project and available provider-side enforced limits as a
second layer. The current [project guidance](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)
distinguishes monitoring from enforced limits and notes possible enforcement lag.
Verify the actual account's behavior; local admission remains primary. Stop before
the ceiling with a 20% uncertainty margin; do not promise a mathematically exact
external billing cap when provider accounting/termination can be delayed.

Cost formula for the approved rate card:

`reserved USD = input_upper_bound * input_rate / 1e6 + output_cap * output_rate / 1e6 + embedding_upper_bound * embedding_rate / 1e6 + any explicitly enabled charges`

Reserve uncached input pricing unless a higher applicable cache-write rate or
other mandatory charge requires a larger bound. Do not assume cache discounts,
Batch API discounts or that a ChatGPT subscription pays for API calls. Keep
background/Batch API execution out of scope; “batch” below means serial local cases.

## 8. Bounded progressive execution proposal

Every row requires an explicit approved manifest. A stage is not automatic
authorization for the next stage; caps are maximums, not spending targets. Count
indexing separately, then include all stages in one cumulative authorization ledger.

| Stage | Work | Attempt ceiling | Total reserved-token ceiling | USD ceiling | Run deadline |
| --- | --- | ---: | ---: | ---: | ---: |
| 0 | Offline identity/schema/ledger/failure tests | 0 paid | 0 | 0 | Test-specific |
| 1 | API compatibility: one understanding call, one claim-composition call with fictional approved test facts, two embedding inputs | 4 | 50,000 | $0.10 | 2 minutes |
| 2 | Fresh corpus indexing; stop if eligible inventory or lifecycle differs | 70 | 600,000 embedding input | $0.05 | 10 minutes |
| 3 | Eight-turn end-to-end smoke, two turns per main language | 50 | 600,000 | $1.00 | 10 minutes |
| 4 | Sixteen-turn stratified pilot with corrections and negative evidence | 100 | 1,200,000 | $2.00 | 20 minutes |
| 5 | Existing 19 journeys / 45 turns, using real interpretation | 300 | 2,700,000 | $5.00 | 45 minutes |

Proposed cumulative authorization maximum: **$8.15**, reduced by the 20% admission
margin and any earlier stops. The exact budget must be recomputed and approved
after the model/rates/full payload sizes are frozen. For the candidate rates,
even 100,000 embedding input tokens cost about $0.002 with the small embedding
model, while Responses schema/context and output reservations dominate. Stage 2
counts include the expected 61 indexed chunks plus bounded recovery allowance;
do not force the count to 61 if the fresh approved corpus legitimately differs.

Maximum per-turn work can be one analysis, four scoped embedding calls and one
composition, so 45 turns can require up to 270 attempts before indexing. Caching
can reduce this, but caps must not assume it. A $5 limit is permission to stop
early if payloads/rates exceed the bound, not a promise all 45 turns fit.

Stage 1 verifies compatibility only, not full-engine accuracy; label its direct
adapter facts distinctly. Stage 3 exercises actual services. Expansion gates:
valid hosted schemas/vectors, correct ledger reconciliation, no invariant breach,
no unresolved auth/accounting failure, and human review of the preceding results.
Any critical failure stops the stage. Do not re-run a paid batch to hide failures;
preserve its manifest/results and propose a separately authorized diagnostic run.

## 9. Scenarios and benchmark design

Version a 4.5C evaluation manifest referencing canonical facts by identifier and
dataset digest. Reuse the 19/45 baseline texts without their injected semantics;
add continuity retest texts as separately identified cases, not silently to the
baseline totals. Freeze expected outcome, requested predicates, SKU/comparison,
requirements, committed language and required fact conditions per turn.

| Scenario family | Required observations |
| --- | --- |
| English / Sinhala / Tamil / Singlish discovery | Incomplete product -> size clarification -> exact variant; evaluate Unicode, romanized spellings and ordinary mixed-language variants. |
| Pending price/warranty | “Nonstick frying pan price” -> “24cm” returns approved TEST-NF-24 price LKR 3,850; warranty variant returns 12 months with all approved conditions, not bare duration. |
| Language continuity | Singlish price -> English request while size is pending -> “24cm”; selected product -> Tamil/Sinhala response preference; language-only turns preserve the business request and provenance. |
| Corrections and comparisons | 24cm -> 28cm, SKU replacement, coating correction, selection among comparison candidates; ambiguous/contradictory size/SKU must clarify. |
| Requirements | Add/remove/replace induction/budget requirements; ordinary follow-ups retain them; distinguish negation and requirement removal from topic change. |
| Explicit topic/reset | Price -> warranty -> explicit general; new topic and closed/reset conversation must not revive an unrelated request. |
| Delivery/returns/care/cooking | Use canonical eligibility and conditions; keep cooking separate from product safety/compatibility; informational refund policy differs from refund action. |
| Missing and negative evidence | Unsupported oven temperature, missing compatibility, conflicting warranty, withdrawn and expired sources; no eligible answer -> established fallback/handoff, never invented data. |
| Human assistance | Complaints, damage, refund actions, order/status and unsupported business actions route to staff assistance without claiming execution. |
| Provider failures | Mock-only timeout/auth/rate-limit/incomplete/refusal recovery and committed-language behavior; do not deliberately purchase failures to test them. |

Smoke manifest: two turns per English, Sinhala, Tamil and Singlish. For example,
English price/size, Sinhala warranty/size, Tamil variant/specification then coating
correction, Singlish price then language change. The pilot/full sets complete the
three-turn language-only-pending flow and include missing-knowledge and handoff
cases. Assign exact translations from reviewer-approved fixture text before paid
execution rather than improvising authoritative native benchmarks.

Separate calibration cases from held-out accuracy cases. Keep open-ended manual
exploration distinct from scripted accuracy denominators. Record every planned
journey before startup, including unstarted/incomplete due to budget/deadline.
No expected state or fact is sent to analysis; composition receives only retrieved
eligible sources and committed discovery state, as in the ordinary engine.

## 10. Metrics and human review

Report numerator, denominator, missing/unknown counts and language slice for each
metric. Preserve original attempts, failed cases and incomplete work. Do not call
a short smoke pass a statistically reliable production-accuracy estimate.

| Metric | Definition |
| --- | --- |
| Intent/topic accuracy | Correct expected intent and requested information / labeled evaluable turns; explicit general and omission are separate labels. |
| Product selection | Exact correct SKU / turns requiring a resolved selection; premature selection on ambiguous turns counted separately as an error. |
| State continuity | Correct retained/changed request, predicates, requirements, language and provenance / labeled transitions. |
| Retrieval recall | Required eligible fact IDs present in top-three evidence / required fact IDs, by language and query kind; distinguish no eligible evidence from missed evidence. |
| Grounded precision | Valid supported model-proposed claims / all proposed claims; separately report claims rejected before rendering. |
| Factual completeness | All required predicates, values and conditions rendered / answerable labeled turns. Safe refusal is not a correct complete answer when evidence exists. |
| Handoff/clarification | Correct handoff recall, unnecessary handoff rate, correct clarification and premature-answer counts; insufficient knowledge is a distinct outcome. |
| Language correctness | Requested/committed language exact match; native human quality scores below measured separately from language code. |
| Latency | Analysis, indexing/query embedding, retrieval DB, composition, finalization and end-to-end times; p50/p95/max with sample counts and cold/warm labels. Record deadline/cancellation failures. |
| Cost | Provider-reported tokens, reservation/unknown exposure, retries, estimated reconciled USD per stage/turn/outcome; indexing versus chat costs; optional later billing reconciliation. |
| Coverage | Planned, started, completed, failed, incomplete and unstarted journeys/turns, with stop reason. |

JSON and CSV must agree with terminal summaries. Use actual provider/model names,
embedding profile and `real_provider_evaluation` labeling; do not reuse
`actual_paid_cost=0` or the mock report's milestone/accuracy labels. Export only
allowlisted fictional text/IDs, sanitized errors, review state and metrics.
Protect CSV spreadsheet cells from formula interpretation. Save the requested
model/rate/prompt/schema/benchmark/dataset digests and attempt ledger references.
Never export API keys, database URLs, headers, raw provider errors or hidden
reasoning text. Aggregate token metadata is sufficient.

Native review is mandatory for Sinhala, Tamil and Singlish before claiming
language readiness: a fluent reviewer for each relevant language reviews every
pilot/full multilingual draft and its input/expected intent, including all safety
fallbacks and language switches. Score comprehension, naturalness, terminology,
condition preservation and code-switch appropriateness from 1–5. A second reviewer
adjudicates critical disagreements. Until completed, mark language conclusions
**native review pending**, even if automated language codes match. English business
review must likewise confirm policy/condition fidelity.

Suggested advancement criteria, to freeze before paid execution:

- Offline: all 698 baseline cases preserved/pass, plus new isolation, ledger,
  compatibility and real-runner mock-transport tests. No live calls in ordinary CI.
- Every stage: zero unsupported customer-facing facts, ineligible citations,
  condition omissions on answered questions, ownership/provenance violations,
  review bypasses or delivery events. A violation blocks progression.
- Smoke: all planned cases complete and match their critical expectations; any
  mismatch is reviewed before expansion rather than averaged away.
- Pilot/full target: at least 95% exact product/topic/continuity accuracy and 95%
  answer completeness on eligible answerable turns, 100% expected critical
  handoffs and expiry/withdrawal rejection. Report actual small denominators;
  language-specific misses require review even when aggregate passes.
- Native reviewers: no meaning-changing factual/language error and median quality
  at least 4/5 per language; unresolved critical review blocks language approval.
- Initial latency target: p95 end-to-end <=30 seconds and no turn beyond its
  60-second hard deadline. A small sample cannot establish a stable p95 SLA.
- Accounting: no attempt without prior reservation; all usage reconciled or
  conservatively retained as unknown; no authorized-limit breach or hidden calls.

These are proposed evaluation gates, not new defects in accepted 4.5B and not
production service-level guarantees.

## 11. Credentials, privacy and operational safeguards

Use a dedicated OpenAI project with only necessary endpoint/model permissions,
an operator-controlled short-lived/revocable key where available, and separate
evaluation DB secrets. Inject secrets through an approved credential manager into
only the foreground process. Never paste secrets into commands, screenshots,
reports, committed compose files or private environment files. Redact subprocess
errors and keep `trust_env=False`, no redirects and the intended API hostname.

Use only the versioned fictional dataset and typed fictional messages. The new
database contains no customer history copied from development or the persistent
mock evaluation. Display the external-data disclosure and require confirmation
before a paid session; stop if non-fictional input is supplied. Human confirmation
and data minimization are still necessary; an automatic text filter is not proof
that arbitrary manual input contains no personal information.

Keep `store=false`; no remote conversation IDs, files, tools or background mode.
The [OpenAI data-controls documentation](https://developers.openai.com/api/docs/guides/your-data)
states that API data is not used for training by default absent opt-in, but abuse
monitoring may retain content, ordinarily up to 30 days, with stated exceptions.
`store=false` is not a claim of Zero Data Retention; special retention controls
require eligibility/approval. Confirm project/account data settings before paid
execution. Do not infer regional residency from running PostgreSQL locally.

Default local sanitized-result retention proposal: 30 days, then explicit
operator review for deletion/archival. This is a proposed local policy, not a
change to existing records or provider retention. Preserve acceptance reports
without secrets. Verify the mock container/dataset unchanged before/after new
environment setup using authorized read-only identity/fingerprint checks.

## 12. Risks, impact and response

| Risk / status | Severity and practical impact | Planned response |
| --- | --- | --- |
| Paid-accounting gap confirmed in current mock tooling | High readiness gap: outer counters miss retries, setup indexing and uncertain calls. Not a demonstrated security exploit. | Attempt-level durable reservations, no retries by default, conservative unknown charges, tests before activation. |
| Mock semantic leakage confirmed | High validity risk: supplied deltas can manufacture apparent model accuracy. | Raw-message path; expected data isolated to evaluator; tests proving no oracle input. |
| Mixing embedding spaces | High potential grounding/recall risk. | New DB, exact profile/model validation, real-only corpus and isolated comparisons. |
| Existing offline gate incompatible with live runner | High isolation concern if bypassed broadly. | Separate typed profile and explicit scoped authorization; unchanged offline/default protections. |
| Short expiry versus network latency | Medium setup/reliability risk. | Bounded supported recovery, immutable deadlines/history, incomplete setup on failure. |
| Hosted schema/model changes | Medium compatibility risk; mock success does not establish hosted support. | Capability/rate manifest and tiny compatibility stage, no fallback model/schema weakening. |
| Multilingual recall or rigid rendering quality | Medium quality risk, especially Sinhala/Tamil/Singlish. | Language slices, native review, separate embedding calibration and renderer/model metrics. |
| Unknown cost after timeout/cancellation | Medium residual operational risk. | Keep worst-case reservation, stop, reconcile later; do not promise zero cost on errors. |
| Manual disclosure or secret logging | High potential privacy impact; no incident found in this assessment. | Fictional inputs only, narrow secret scope, allowlisted exports, sanitized error paths and operator review. |
| Earlier intermittent expiry failure | Historical unresolved reliability uncertainty. | Preserve its history and unchanged assertions; do not declare it fixed from one passing run. |

No restricted security-specific investigation or audit was performed. Ordinary
configuration/functional regression checks are proposed here. Any specialist
security/privacy/compliance sign-off needed by the owner remains separately scoped;
it is not replaced by this evaluation plan or permission to make paid calls.

## 13. Implementation sequence and approval boundaries

1. **Approve design and offline work.** Agree database profile, model-selection
   process, accounting semantics, native-review owners and acceptance metrics.
2. **Implement isolation/preparation offline.** New compose/config/CLI namespace,
   lifecycle-based importer/index-provider seam, dataset readiness manifest,
   exact identity checks and cleanup/retirement instructions. Preserve old offline
   defaults and every persistent mock record.
3. **Implement paid-attempt control offline.** New ledger/authorization manifest,
   transport accounting, tokenizer/rate profile, process deadlines, failure-only
   diagnostics and bounded resume. Test using HTTP mock transport and isolated DBs.
4. **Implement real-runner orchestration offline.** Explicit dependency injection
   for provider/embedder, existing process_message path, manual UI/history and raw
   scripted texts. Report proposed/accepted claims, state and eligibility without
   making any live request. Keep existing simulator unchanged in supported behavior.
5. **Implement benchmark/review reporting.** Golden canonical expectations,
   planned-work accounting, provider usage/cost latency metrics, native-review forms
   and JSON/CSV parity. Freeze manifests before evaluation.
6. **Validate and independently accept implementation.** Focused tests first,
   then one separately authorized guarded full backend run (698 plus additions),
   Ruff, diff checks, migration head/drift/round trips. Any migration affecting
   shared schema requires its own compatibility evidence. Do not automatically
   repeat a failing full run.
7. **Obtain separate paid-execution approval.** Operator supplies project key,
   approved rate/model manifest, actual budget and exact stages/limits. No key
   needed for steps 1–6. Model/project inspection that requires an API request also
   belongs to this explicit authorization boundary.
8. **Execute stages 1–3 only, then stop for result review.** Expand to pilot/full
   only with authorization and native-language review arrangements. Preserve failed
   attempts/results and disclose incomplete work.

Proposed implementation areas: new `app/evaluation/real_*` modules, new isolated
compose profile, narrow provider transport instrumentation, provider-injection
seams in preparation, dedicated regression tests and this plan's eventual operator
guide. Exact filenames/CLI commands will be finalized during approved offline
implementation. Do not publish runnable live-enabling commands before those guards
exist. No broad business-engine rewrite, real customer imports, production rollout,
WhatsApp integration or background scheduling is included.

### Required regression inventory

- Reject mock/development/production URLs, reused credentials, wrong dataset,
  wrong vector profile, occupied ports, normal DB fallback and live flags in the
  unchanged offline simulator. Verify no setup/cleanup targets another instance.
- Real adapter with mock transport: nullable topics, language changes, unsupported
  schemas, refusals, incomplete output, invalid vectors and invalid claim objects.
- Full continuity journeys with real-runner dependency injection and mocks:
  price/warranty -> size, language-only pending/selected, corrections, comparisons,
  requirements, general/new topic/reset and committed-language provider failures.
- Evidence eligibility: expired/withdrawn/conflicting/missing knowledge, approval
  changes during indexing, stale cached vectors, interrupted indexing recovery,
  no renewal of published expired evidence and all existing lock/expiry assertions.
- Budget boundaries: before startup/indexing/analysis/retrieval/composition/retry,
  unknown usage, timeout after reservation, rollback/crash resume, duplicate-run
  ownership, output/reasoning counters, cumulative stage caps and unknown prices.
- Deadline boundaries: before first journey, between journeys, during conversation
  and slow response; no further attempts after stop; all planned counts consistent.
- JSON/CSV/terminal parity, native-review pending markers, no oracle leakage,
  sanitized exports, no hidden billing-zero assumption, no unsent delivery record,
  no outbound enqueue or scheduling, operator secret configuration not exported.
- Preserve all existing 698 cases, synthetic trial behavior and mock simulator
  acceptance history. Test new code with fictional isolated data and mock HTTP;
  paid smoke tests must never be part of default automated regression execution.

## 14. Approval requested and current stopping point

The architecture is feasible using the existing engine. The missing pieces are
isolated live-evaluation configuration/preparation, raw real-provider runner,
attempt-level accounting/deadlines and measured reporting/native review—not a
replacement conversation engine.

Next approval should authorize **offline implementation and isolated mock testing
only**, with paid activation still disabled. Paid stages, exact models, credentials
and budgets require a later explicit decision. This assessment stops after adding
and checking this plan; no implementation or paid execution has begun.
