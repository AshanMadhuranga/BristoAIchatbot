# Phase 3 — Milestone 4.4: Multilingual Conversation Intelligence

## Second acceptance corrections

The second independent review reproduced three further defects before correction:
complete valid evidence from a different variant passed fresh review; runtime could
insert a completed legacy row for a discovery conversation; contradictory comparison
constraints caused a database rejection and left the durable claim running.

Factual revalidation now constructs `DecisionContext` from the locked discovery head
(or the current finalizer's validated proposal), never from result identity fields.
The existing evidence batch retains refreshed variants and their parent products
before its single database clock sample. Pure checks bind every revision and fact
subject to product/variant/category, market, language, requested information,
active constraints and the permitted comparison subjects. Family-wide and general
policies remain usable when applicable. A comparison must cover both selected
subjects. Public approved facts can be reused between conversations with identical
contexts; changing a processing source or substituting inconsistent context fails.
Python factual validation adds no queries or locks after the batch clock.
Persistence still executes database guards, and the returned review decision takes
a fresh evidence snapshot. No provider is called during any eligibility check.

Revision `f29b7c103ae6`, after `e17c6a42b905`, changes frozen security DDL only;
it adds no columns and rewrites no existing records. All new claims must start
running and empty, with a current source hash and ownership binding. The trigger
locks source then conversation for direct SQL and conflict paths, using the same
order as orchestration. Source identity, hash, provider/model, ownership and format
are immutable for legacy and new records. A source message cannot change conversation
or direction after a processing claim exists. Claim insertion locks the message so
a concurrent move waits and is then rejected. Terminal claims cannot return to running.
Runtime cannot insert completed results or use conflict updates to retarget claims.

Legacy processing remains supported for conversations with discovery version zero,
no discovery head and no prior conversation-format processing claim. The first
committed format-2 claim establishes the boundary even if analysis fails before
creating a discovery head. A conversation with discovery audit counters also
requires conversation-format claims even after an authorized head retirement.
Disabling `AI_CONVERSATION_ENABLED` stops new processing for those conversations
before claim creation or provider execution; it never silently downgrades them.
Re-enable the reviewed mode to continue. Do not clear history or reset counters as
a workaround. Existing legacy rows retain their data and remain eligible where
their original legacy conversation and all other freshness/evidence checks permit.
An empty new conversation still supports normal conversation-disabled processing.

Runtime provisioning verifies all three enabled guards and the owner-controlled function
policy tag installed by this revision. The tag is PostgreSQL function metadata,
not authorization derived from a caller's session settings. No new write grants
are added. Message-table and source-guard ownership are rejected for runtime;
destructive/trigger grants on messages, conversations and processing are revoked.
Existing role, PUBLIC and inherited-privilege restrictions remain. Downgrade
refuses discovery audit counters or format-2 records; with only
legacy data it restores the frozen predecessor and preserves those records.

Candidate filtering is shared by single selection and comparisons. Contradictions
return a targeted conflict clarification while keeping only valid unresolved
candidates. Clarification answers can refine that retained set. Complete proposals
are checked against the frozen database contract and current source/generation
before persistence. Invalid proposals record `invalid_discovery_proposal` without
changing the discovery head or replaying the provider.

The discovery guard identifies recognized rejections with SQLSTATE `BD001` and
constraint name `discovery_proposal`. Finalization uses a savepoint for the proposal
write. On that specific rejection the savepoint is rolled back before durable
failure diagnostics are recorded; pre-savepoint source/conversation/claim locks
remain held. Ownership and freshness are rechecked, and an existing terminal
outcome is preserved. Queue ownership is checked again before finalization.
The internal `before_claim` hook is an idempotent ownership verifier; it runs
before the initial claim and again before finalization, in source-first lock order.
Unrelated database errors and commit failures propagate and retain the existing
uncertain-claim recovery policy. Error bodies, customer text and SQL details are
not copied into diagnostics. None of this authorizes automatic provider retries.

Correction-pass files: `app/services/ai_orchestration.py`, `conversation_discovery.py`,
`discovery_integrity.py`, `evidence_context.py`, `knowledge_lifecycle.py`,
`provision_runtime.py`, `knowledge_security.py`,
`migrations/versions/f29b7c103ae6_processing_context.py`,
`tests/test_whatsapp_postgres.py`, `tests/test_m44_final_corrections.py` and this
document. That correction pass contained 28 files. The trial compatibility and
business-flow corrections below extend the milestone inventory.

The independent legacy-INSERT probe now expects SQLSTATE `42501` at insertion,
rather than waiting for review eligibility. Its original archive is retained.
Historical-corruption setup still uses owner-only injection in generated schemas.
Validation records distinguish each correction pass below; historical counts do
not establish validation of later changes.

## Acceptance corrections

Corrections use structured catalogue constraints, preserve customer-wide induction,
dishwasher, budget and intended-use preferences across product switches, and give
complaints/safety decisions precedence over greetings and closing messages.
Unknown coatings fail closed. New exact SKUs discard inherited size/coating values;
contradictory attributes explicitly supplied with the new SKU still require clarification.

Revision `e17c6a42b905` follows `d64b218af903`. It freezes the complete discovery-v1
JSON contract and validates inbound same-conversation preference provenance,
candidate identities and selected-variant constraints. Stored state is checked
before provider execution; corruption records `invalid_discovery_state` as a durable
failure, makes no provider call and leaves the state unchanged for operator review.

An immutable `ai_processing.format_version` distinguishes legacy excerpts (1) from
conversation results (2). Runtime cannot downgrade it, remove the discovery binding
or alter new-format source anchors. Fresh eligibility validates rendered text and
requires human review independently of optional JSON flags. Legacy answers must
match their approved excerpts exactly. Runtime DELETE/TRUNCATE/TRIGGER privileges
on conversations/processing are revoked; unsafe trigger ownership, replication
privileges and permission to set `session_replication_role` are rejected.

Compatibility is supported only by matching approved boolean catalogue attributes
and published canonical induction/dishwasher facts. Missing or negative evidence
hands off. These static facts do not provide an inventory or retailer integration.
The new renderings also require native-speaker review before live evaluation.

Upgrade backfills format markers from existing discovery bindings and aborts with
a sanitized error if existing discovery state fails validation. It never guesses or
repairs preferences. Downgrade refuses active format-2 records or discovery heads;
an authorized audit export/retirement is required before removing the boundary.

The archived recovery probe originally wrote malformed state as runtime. That
setup must now be rejected. Its permanent equivalent injects historical corruption
as owner with a temporarily disabled trigger **only in a generated test schema**,
then verifies durable failure, zero provider calls, no replay and no silent repair.
The other ten archived acceptance cases retain their original setup and assertions.

This is an opt-in, manual, mock-only foundation. It does not authorize customer
replies, scheduling, live model evaluation or persistent demonstration imports.
Milestone 4.3's exact-excerpt path remains the default.

## Configuration and execution boundary

`AI_CONVERSATION_ENABLED=false` is the new default. Existing controls stay
`AI_PROVIDER=mock`, `AI_OPENAI_ENABLED=false`, `AI_SCHEDULING_ENABLED=false` and
`WHATSAPP_OUTBOUND_ENABLED=false`. The conversation branch fails before creating
a claim when the provider or these controls are incompatible. The queue worker
also rejects conversation mode; only existing explicit `process_message` / draft
CLI entry points are used. Webhooks do not start providers or send replies.

There are no new endpoints, dependencies, embedding models or vector dimensions.
The existing 1,536-dimensional interface and deterministic test embeddings remain.
The OpenAI adapter's new contracts are exercised through `httpx.MockTransport`
only. Running that adapter directly is not an authorized evaluation procedure.
The default mock returns an unknown understanding and a safe clarification; it
does not pretend to implement natural language understanding.

## Conversation flow

1. Existing source-message then conversation locks establish the durable unique
   AI processing claim. Capture discovery version and ownership generation.
2. Release the transaction. Read a bounded approved catalogue snapshot (100
   variants maximum), then close its session. Supply bounded history, discovery
   state and canonical catalogue labels to semantic provider analysis.
3. Validate `ConversationUnderstanding`. Detected language is distinct from an
   explicit response-language request. Explicit preferences persist across turns;
   otherwise the detected language follows the current message. Existing customer
   profile language can seed the preference.
4. Apply the structured discovery delta. Resolve labels/SKUs/size/coating against
   the existing approved catalogue resolver. Candidate variants are unresolved,
   never recommendations. Keep candidate constraints across clarification. An
   explicit unknown product switch clears the old selection. Size corrections
   resolve within the family; coating corrections can use uniquely matching
   approved sibling family stems. Ambiguity asks a targeted question.
5. Retrieve approved applicable evidence using existing lexical/vector retrieval.
   Retrieve the response language first, then English for supported translation.
   Comparisons are bounded to two resolved products. General cooking retrieval
   remains separate from product-specific care and safety instructions.
6. Compose supported structured claims outside all database transactions. Render
   independently from approved canonical facts, not provider-written prose.
7. Reacquire source, conversation and processing locks in the existing order.
   Check current source/hash, ownership generation and captured discovery version.
   Batch all required document locks (sorted UUID) before all catalogue locks
   (sorted UUID), including both proposed and previous discovery candidates so
   fallback decisions cannot add locks out of order. Refresh and check integrity
   before one database wall-clock sample. No validation queries follow that sample.
8. Commit the new discovery head/version and AI result atomically. Superseded,
   failed or uncertain work cannot overwrite the head. Completion rollback leaves
   the durable running claim for existing quarantine/recovery, never provider replay.
   Withdrawal of evidence preserves validated product understanding without an
   answer. Invalidation of a newly requested product commits an unresolved head;
   it never silently restores the previous product.

`conversations.discovery_state` is a versioned JSON head, with source ID/hash,
ownership generation, detected/response language, phase, intent, requested
information, canonical product/category/variant identities, unresolved candidates,
pending clarification and bounded preferences. Preferences record message identity,
confidence and `confirmed`/`inferred`. Confirmation requires an exact canonical
scalar anchored in the source span; provider confidence alone is insufficient.
Evidence quotes are validated against the latest message but are not copied into
understanding metadata. No new raw message or customer-contact storage is added.

`ai_processing.discovery_version` binds results to that head. Historical AI
understanding records retain compact proposal metadata for audit. A superseded
proposal is not a committed discovery head. Existing legacy records have NULL
discovery versions and preserve their previous eligibility behavior.

## Grounded translation and factual limits

Operators may pass optional `facts` to existing `create_revision`. These are part
of the immutable content manifest, so review and approval bind their exact values,
conditions, scope, chunk references and source quotes. Editing facts requires a
new revision and approval. Existing revisions are not automatically augmented.
Trusted operator attribution still is not authenticated staff authorization.

Supported predicates: size in cm, approved coating, warranty in whole months,
price in LKR, return-review window in whole days, direct-delivery availability
(including explicit negation), and a small vocabulary of approved care/cooking
instructions. The lifecycle validates fact kind, variant subject, size/coating
against approved attributes, units, numerical representation and exact chunk
bindings. These checks do not independently establish business truth: authorized
review must confirm every canonical fact and all conditions against source material.
Do not encode partially represented policies. Unsupported conditions or richer
claims require handoff rather than omission of material qualifications.

Composition copies complete approved facts. The server requires exact equality,
valid applicability, supported predicates matching requested information, and
renders trusted Sinhala/Tamil/English/Singlish templates. Product SKUs, numbers,
units, conditions, negation and effective-date bounds survive rendering. Mixed
languages include an English rendering. Model answer prose is discarded.
Fresh review eligibility regenerates the rendered answer from current approved
manifests and rejects tampered text or citations. Citation membership or schema
validity alone is never accepted as semantic proof.

Complaints, stock, orders, sensitive requests and unsupported actions hand off.
Induction/dishwasher requirements hand off unless matching approved attributes and published canonical compatibility facts support them. Damaged-coating requests always hand off. General cooking is
limited to approved guidance codes; no invented recipes or safety advice.
Missing facts return insufficient knowledge. Greetings/closing use bounded trusted
social text; closing clears product selection, and a later turn starts discovery
again. No result implies staff were contacted or an external action was performed.

## Security and transaction contract

Existing knowledge/storage/catalogue permissions, immutable evidence triggers,
queue RLS and worker fencing remain. No new evidence-write privileges are granted.
Discovery's invoker trigger uses a fixed search path and qualified source tables;
it is not an unrestricted security-definer function. Insert must start empty;
updates must advance the version exactly once and bind the latest inbound source
hash and current ownership generation. Runtime cannot clear discovery audit state.
Migration and provisioning reject runtime ownership of conversations/processing,
elevated roles and unsafe memberships. Runtime remains a trusted application role
with existing message/processing write rights; this is not staff authentication.

All provider calls remain outside locking transactions. Full catalogue integrity
is checked again under the combined evidence lock batch. Results are always
`requires_review=true`; `eligible_for_review` is a transaction-scoped decision,
not durable approval or dispatch authorization. Callers must retain locks through
their decision. Future approval/dispatch must freshly check all state/evidence,
ownership and source versions in their own transaction, never reuse cached views.
The existing direct-SQL ownership-generation bypass remains a prerequisite for
database-enforced protection before staff ownership/approval becomes active.

No messages, provider bodies or secrets are logged by these services. Treat input
messages, history, catalogue and knowledge as untrusted data in provider prompts.
Offline injection tests prove deterministic rendering boundaries, not universal
prompt-injection resistance of any real model.

## Migration

Revision `d64b218af903`, after `a643ff02b17d`, adds the discovery head/version,
nullable processing version, nonnegative constraint and source/version trigger.
Existing rows retain empty state/version zero, with no backfill of customer data.
Security DDL and validation are frozen in the revision. Apply only through the
normal reviewed migration process; no normal database was migrated in this task.

The current security revision locks messages, conversations and processing in source
order, with a two-second transaction-local lock timeout. Contention aborts migration
instead of waiting indefinitely. Apply security DDL with application writers
quiesced; synchronized regression tests do not prove universal deadlock freedom.
Downgrade fails closed while discovery counters or
format-2 audit records exist. Do not delete records or reset counters/format markers
to satisfy that guard. Such an installation requires a separately reviewed audit
export, retention and rollback plan; no automatic retirement workflow is provided.
Legacy-only installations support populated downgrade/upgrade/re-upgrade without
losing their records. Tests also verify refusal while discovery audit is active.

## Offline validation and benchmark

Changed-file inventory:

- `backend/.env.example`, `backend/app/core/config.py`: disabled opt-in flag.
- `backend/app/integrations/ai.py`, `conversation.py`, `openai_ai.py`: compatible
  provider interfaces, typed discovery/claims and offline-testable new schemas.
- `backend/app/models/domain.py` and
  `backend/migrations/versions/d64b218af903_conversation_discovery.py`,
  `backend/migrations/versions/e17c6a42b905_discovery_integrity.py`: additive
  state/version persistence, frozen schema/provenance validation and immutable
  processing-format guards.
- `backend/app/services/ai_orchestration.py`, `conversation_discovery.py`,
  `discovery_integrity.py`, `fact_grounding.py`, `ai_worker.py`: manual conversation
  branch, freshness, stored-state checks, validated rendering and worker interlock.
- `backend/app/services/knowledge_lifecycle.py`, `knowledge_retrieval.py`,
  `product_catalog.py`, `knowledge_security.py`, `provision_runtime.py`:
  approval-bound facts, complete lock batches, candidate exposure, runtime
  privilege validation and guard installation checks.
- `backend/tests/test_whatsapp_postgres.py`: install discovery guards in generated
  test schemas. `backend/tests/test_conversation_intelligence.py` and
  `backend/tests/fixtures/conversation_benchmark.json`: isolated regressions and
  fictional review fixtures. `backend/tests/test_m44_corrections.py` covers the
  acceptance defects and bypass variants; `backend/tests/test_evidence_batch.py`
  retains independent-session locking checks with consistent legacy excerpts.
- `docs/architecture.md` and this document: architecture and milestone handover.

From `backend` in PowerShell, with local PostgreSQL running:

```powershell
$env:AI_PROVIDER='mock'
$env:AI_OPENAI_ENABLED='false'
$env:AI_OPENAI_SYNTHETIC_TRIAL='false'
$env:AI_SCHEDULING_ENABLED='false'
$env:WHATSAPP_OUTBOUND_ENABLED='false'
$env:AI_CONVERSATION_ENABLED='false'
Remove-Item Env:PYTEST_ADDOPTS -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe tests/run_postgres.py
.\.venv\Scripts\python.exe -m ruff check .
git diff --check
```

The guarded runner targets only `bristo_phase2_test`; new integration fixtures
use generated `webhook_test_*` schemas and actual restricted runtime credentials.
The fixture locally enables conversation mode and selects the fictional `LK`
catalogue, then restores configuration. Normal development/production records
and private environment files are untouched. Do not run ordinary Alembic commands
against the configured development database to repeat these checks.

`tests/fixtures/conversation_benchmark.json` contains fictional inputs, scripted
understanding, expected languages/intents/identities/evidence/outcomes and pending
native review. Its companion integration tests cover multi-turn preferences,
corrections, language switches, withdrawal, concurrency, provider errors, prompt
injection, numerical/negation mutations, permissions and rollback. These are
deterministic contract tests, not a real model-quality benchmark score.

Pre-correction baseline: **386 backend/PostgreSQL tests passed, 0 failed, 0 skipped**
in 1,239.49 seconds. This preserves the 320-test baseline and adds 66 regressions.
One existing Starlette TestClient/httpx deprecation warning remains; no dependency
change was made. The full guarded run includes Alembic upgrade-to-head/schema
drift checks and isolated populated migration round trips. New discovery replay
covers runtime-role-present/absent installations and active-audit downgrade refusal.
The first correction head was `e17c6a42b905`; the second correction head was
`f29b7c103ae6`. The business-flow correction head is `a31d8e20c647`.
Frontend checks were not run because no frontend files change.

First corrective validation: **420 backend/PostgreSQL tests passed, 0 failed,
0 skipped** in 1,829.32 seconds. This includes all original 386 tests and 34
corrective regressions. The same existing TestClient/httpx deprecation warning
remains. Alembic upgrade-to-head and schema-drift checks, populated migration
round trips with and without the runtime role, Ruff and `git diff --check` passed.
That run verified the first correction pass; the second correction pass is
validated separately below.

The original independent probe run reproduced **9 failures and 2 passing
controls** across 11 cases. Permanent equivalents now cover every case:

| Original acceptance scenario | Final result |
| --- | --- |
| Exact-SKU correction discards inherited size | Passed |
| Product switch retains customer-wide requirement | Passed |
| Foreign provenance, malformed candidates, missing required state (3 cases) | Runtime writes rejected |
| Altered response/validation metadata fails fresh review | Passed |
| Extra provider prose is discarded (control) | Passed |
| Independent source edit waits for decision commit (control) | Passed |
| Historical corrupted state cannot leave a running claim | Passed with owner-injected isolated fixture |
| Closing cannot suppress a recognized complaint | Passed |
| Unsupported coating cannot reuse incompatible evidence | Passed |

The archived recovery setup cannot remain unchanged: its runtime corruption write
is itself rejected by the new guard. The owner-injected equivalent tests recovery
without weakening that database boundary. Additional tests cover three corruption
shapes, immutable binding changes, result mutations, approved compatibility,
contradictory constraints and guard-bypass privileges.


## Business-flow acceptance corrections

The independent application review obtained a clean uninterrupted baseline of
466 passed, zero failures/errors/skips, and one existing Starlette/httpx warning
in 1,556.11 seconds. Its nine additional fictional workflow probes produced eight
failures and one passing ordinary-followup control. The failures were reproduced
before this correction pass; all nine retained probes then passed unchanged.
These are offline contract results, not language/model-quality scores.

### Conversation and requirement contracts

- A selected variant need not have an explicit `product` preference: selection
  from comparison candidates is legitimate. A later size/coating correction
  derives an inferred family preference from the selected variant and its prior
  committed source, recording both derivation anchors without claiming a literal
  customer confirmation.
- Label-free comparison followups retain the two established subjects across
  specification, price, warranty, returns, delivery and care questions. Explicit
  single selection, replacement identities, closing and new-topic actions leave
  that comparison. Attribute refinements continue to narrow candidates.
- `DiscoveryDelta.constraints_action` is `add`, `remove`, or `replace`. Add unions
  requirements; remove revokes only listed requirements; replace sets the whole
  list and permits explicit clearing. Null `constraints` retain requirements.
  An unchanged snapshot retains its provenance. Changed snapshots are inferred,
  attributed to the current message, and the operation is retained in processing
  understanding metadata; this is not per-requirement literal confirmation.
- The provider JSON schema requires the operation and `requested_predicates`.
  Older scripted inputs remain readable: omitted operation means add, except an
  omitted operation with an empty list retains the prior explicit-clear contract.
  Omitted requested predicates mean a broad information topic. No history is
  rewritten or automatically relabelled.
- `intent=refund` denotes a requested business action and always hands off, like
  orders, complaints and unsupported actions. An informational return/refund-policy
  question uses `intent=policy`, `requested_information=returns`, and can answer
  only from approved static return-review facts. No refund is performed.

### Retrieval, completeness and language contracts

`requested_predicates` is null for a broad topic or a unique list of one to three
explicit canonical predicates. Specific size/coating questions must name those
predicates; all requested predicates must be covered. Every factual answer must
cover the primary information topic, not merely a retained compatibility
requirement. Broad specifications can include approved requested compatibility;
compatibility cannot substitute for an explicitly requested size/coating, price,
warranty, return window, delivery or care fact. Comparisons must cover both subjects.
The committed discovery head supplies this context during fresh review; result
JSON cannot redefine the requested predicates.

Retrieval keeps all existing product, market, language, publication, approval,
expiry and evidence checks. Native-language chunks without usable canonical facts
no longer suppress approved English fallback. Relevant complete fact objects are
retained, and a bounded source-cover selection chooses at most three sources from
at most twelve candidates. A provider draft that omits required claims still fails
grounding, even when the supplied sources contain the missing facts. Missing
coverage returns insufficient knowledge or handoff; it never invents a value.

General cooking remains separately scoped. If induction/dishwasher requirements
are active, cooking hands off without mixing product/instruction retrieval into
cooking. Requirements remain available for later product questions. This pass does
not implement product-specific cooking suitability assessment.

Failure responses use the applicable validated committed conversation language,
ignoring discovery from an obsolete ownership generation. If analysis has already
validated a new response language, subsequent embedding/composition provider
failures use that language for the error response. Provider failure still leaves
the discovery head unchanged, retains sanitized error codes and never replays a
provider call. An uncommitted preference change is not durable acceptance.

### Migration and file inventory

Revision `a31d8e20c647` follows `f29b7c103ae6` and is the current head. It extends the
frozen discovery validator with optional bounded `requested_predicates`, preserving
all prior source, preference-provenance and candidate checks. It adds no columns,
rewrites no records, changes no grants and leaves the processing guards/policy tag
intact. Older heads without the key remain readable. Migration takes the existing
source/conversation/processing table order with a two-second local lock timeout;
apply only through the normal reviewed process with writers quiesced.

Downgrade refuses heads or processing audit metadata containing the new key,
including its null broad-topic marker. Do not clear history to bypass that refusal;
a separately reviewed retention/rollback plan is required. Legacy-only populated
round trips remain supported. No normal application database was migrated.

This pass changes `app/integrations/conversation.py`, `openai_ai.py`,
`app/services/conversation_discovery.py`, `fact_grounding.py`, `evidence_context.py`,
`ai_orchestration.py`, the new migration, `tests/test_whatsapp_postgres.py`, the new
`tests/test_m44_business_flows.py`, and milestone/trial/architecture documentation.
The earlier trial correction in `app/services/openai_trial.py` and
`tests/test_openai_trial.py` remains part of the milestone and is preserved.

The permanent business-flow module includes all eight reported failures and the
successful review control, plus operation semantics/provenance, comparison
transitions, size/coating derivation, six-language failure continuity, explicit
language changes before composition failure, multilingual/retired-evidence fallback,
refund-policy information, primary-topic completeness, explicit specification
coverage and populated migration/active-audit downgrade tests.

At the business-correction checkpoint, the inventory was 33 files: 18 modified tracked
files and 15 untracked source/test/documentation files. `git diff --stat` alone
omits untracked files. The new permanent module collects 48 cases; review artifacts
under ignored `backend/test-results/m44-review/` are not application deliverables.

Final correction validation:

- Before correction, the retained probes reproduced **8 failed, 1 passed, 0
  errors/skips, 1 warning** in 66.38 seconds. After correction, the same nine
  probes passed unchanged in 52.65 seconds.
- Focused business/conversation/correction/trial selection: **225 passed, 0
  failed/errors/skipped, 1 warning** in 1,123.81 seconds. This included the first
  44 permanent business cases. The final transition/ownership/legacy-migration
  selection passed **11 cases**, with 37 deselected and one warning, in 84.92
  seconds.
- Final uninterrupted documented guarded backend suite: **514 passed, 0 failed,
  0 errors, 0 skipped, 1 warning** in **2,215.82 seconds**. This preserves all
  existing 466 cases and includes all 48 permanent business-flow cases. Synthetic
  trial success, timeout, rate-limit, one-use and no-reprocessing cases passed.
- Alembic upgrade-to-head/schema-drift checks and populated migration round trips
  passed in the isolated test database. The single head is `a31d8e20c647`. Ruff
  and `git diff --check` passed. No frontend files changed or browser checks ran.
- The one warning is the existing Starlette/httpx deprecation. The full runner
  used approved execution outside the filesystem sandbox because pytest's Windows
  temporary-directory setup/cleanup had previously failed inside it. No ACL or
  application protection was changed. Logs are retained in ignored
  `backend/test-results/m44-review/corrections-*.log`.

The reported functional findings have no remaining failing regressions. Independent
acceptance review is still required. Native template/model-quality review, business
approval of real facts, normal-database migration and any controlled real-provider
evaluation remain outside this task. No live request, outbound send, automatic
scheduling, normal application data change, commit, push, merge or Milestone 4.5
implementation was performed. This validation is not a security audit; the existing
separate ownership/authorization specialist-review prerequisite remains.

## Subsequent Milestone 4.4 reliability stabilization

The preceding 514-pass run is historical implementation validation, not the final
acceptance decision. Later independent runs recorded an unexplained expiry
assertion failure, then a supersession assertion failure and four Windows setup
errors. See [the stabilization ledger](m44-stabilization.md) for the exact history,
deterministic ordering fixtures, supported Windows execution context, actual
database lock-wait synchronization, failure-only test diagnostics and new results.
Application ordering, expiry and business functionality remain unchanged. The
historical expiry cause remains unresolved. P4/P5/P7/P8 and M4.5 are not started.

## Milestone 4.5 prerequisites and review priorities

1. Independent review of state/version fencing, lock batches, migration guards and
   canonical fact approval/rendering. Review normal-path compatibility separately.
2. Native Sinhala/Tamil/Singlish review of every template and fictional benchmark
   expectation; measure real language extraction, corrections and response quality
   only in the separately approved evaluation milestone.
3. Extend the supported fact vocabulary only with explicit semantic validation and
   native-reviewed renderers. Complete business confirmation of facts/conditions;
   no fictional value constitutes Bristo approval.
4. Define an authorized staging evaluation boundary, model/schema compatibility,
   token/request budgets, privacy controls and failure quarantine before enabling
   any real provider. This task neither begins evaluation nor persistent imports.

Limits: bounded catalogue/context, constrained templates, no universal semantic
verification, no staff UI/authentication, no inventory/retailer/order integration,
no automatic follow-up or outbound action. Publication changes and newer messages
can invalidate drafts at any time; human review remains mandatory.

Correction-pass files include `app/services/discovery_integrity.py`,
`migrations/versions/e17c6a42b905_discovery_integrity.py`,
`tests/test_m44_corrections.py`, and updates to orchestration, discovery, canonical
facts/contracts, models, provisioning, runtime validation and fixture installation.
`tests/test_evidence_batch.py` now reverses the legacy response excerpts together
with its citations: its original independent-session lock-order assertions remain.
The corrective revision imports only its frozen predecessor during downgrade;
upgrade and the JSON contract have no mutable application-service dependency.
