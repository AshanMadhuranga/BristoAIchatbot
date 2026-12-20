# Milestone 4.3 — product-aware retrieval

ProductVariant is the stable SKU identity below an existing Product family.
Each variant has a market, size, coating, approved attributes and approval hash.
ProductAlias stores normalized, reviewed lookup phrases. Repeated names across
sizes are intentional and produce clarification until a unique variant is known.

Variant approval binds SKU, family ID, market, size, coating, attributes and aliases.
Approved identities and aliases are immutable in PostgreSQL. Archive a variant or
flag conflicting facts to remove eligibility. Archived variants cannot be revived;
catalogue version editing requires a future reviewed workflow. Runtime has SELECT
only on variants and aliases. Operator changes take an exclusive per-variant
transaction advisory lock in the database trigger. Evidence creation and final
eligibility take a matching shared lock. Use one variant update or one document
publication per operator transaction, preserving the existing evidence lock order.

## Resolution and retrieval

ProductAwareRetriever resolves exact SKU first, then approved names/aliases and
explicit cm/coating constraints. Unknown SKU-shaped identifiers, competing SKUs,
multiple matches, wrong markets and unavailable approvals produce
clarification_required before any embedding request. Known stock/reservation
requests return human_handoff without stock claims. Existing provider intent
routing continues to hand off prices, availability and policies conservatively.

Bounded chronological customer messages retain validated family/alias candidates
across clarification turns. For example, `nonstick frying pan warranty` followed
by `28cm` selects the 28cm candidate; an ambiguous alias is not a selected variant.
Recognized size/coating answers refine the candidate set. After a unique selection,
a size correction may select another approved size in the same family. An exact
SKU replaces the prior selection. Only an explicit, conservative follow-up grammar
inherits context. Unknown product phrases such as `24cm nonstick wok warranty`
clear the old context and require clarification, including on subsequent generic
follow-ups. There is no durable preference engine or general multilingual
extraction. Singlish support uses approved aliases; this is identity matching,
not a language-understanding accuracy claim.

Resolved product, variant, category, market and response language constrain
the existing published-only query. Variant applicability and its approved hash
are part of a new revision manifest. Existing revision manifests retain their
original hashes and NULL variant applicability. Product/variant mismatches are
rejected at revision creation. Product-specific evidence is never selected as
global evidence for an unknown variant.

Within structured scope, search combines cosine relevance with a bounded lexical
boost from PostgreSQL simple full-text ranking. The existing minimum cosine score,
20-candidate cap and three-source cap remain. The lexical weight is an initial
deterministic ranking rule, not a measured multilingual quality guarantee.
No ANN index or model change is introduced. SKU and normalized alias lookup have
database indexes; identity resolution currently scans approved market candidates
and needs measured optimization before a large catalogue rollout.

Source document/chunk IDs, revision IDs and manifest hashes remain in citations.
Withdrawal, expiry, supersession, manifest integrity and embedding checks remain
active. Catalogue conflicts and archival also invalidate future eligibility for
variant-bound evidence. Existing queue fencing, source idempotency, conversation
ordering and mandatory human review apply as before.

Multi-source eligibility uses `published_batch`: discover the complete bounded
evidence set, deduplicate document IDs and take their shared evidence locks in
lexicographic UUID order, then take distinct shared variant locks in the same UUID
ordering. Refresh documents, revisions, publication pointers, chunks and source
state; check manifest/catalogue integrity; finally sample PostgreSQL
`clock_timestamp()` once. Every revision's effective dates use that same sample.
There are no further lock acquisitions or database reads after the sample.

Draft eligibility rejects the whole citation set if any source is invalid.
Retrieval locks all bounded candidates before checking dates, drops invalid
candidates and rechecks structured applicability and embedding/source hashes on
refreshed data. Initial SQL scope/date predicates are candidate-selection
optimizations, never authorization; effective dates are rechecked against the
post-lock batch timestamp. An earlier candidate cannot survive expiry during a
later lock wait. Repeated chunks/documents/variants do not add duplicate locks. Published
single-source checks reuse the batch mechanism. Publication and final indexing
retain document-before-catalogue order; indexing releases snapshot transactions
before embedding I/O. Catalogue invalidation owns its variant lock and does not
take document locks.

Decision callers must gather the entire evidence set up front and hold the caller
transaction through the decision commit. Do not validate disjoint partial batches
successively in one transaction after catalogue locks have already been taken;
start a new decision transaction if the evidence set changes. The returned
`EvidenceBatch` is an ephemeral snapshot, never durable approval or dispatch
authorization. No provider calls belong inside this transaction. Stable lock
ordering and tested concurrent sessions are not a claim of universal deadlock
freedom; operator transactions must continue to follow the documented one-document
or one-variant workflow.

## Configuration and entry points

AI_KNOWLEDGE_MARKET defaults to fictional. The explicitly enabled manual OpenAI CLI
uses ProductAwareRetriever with this market. This change does not authorize a live
request. AI_PROVIDER remains mock, scheduling/OpenAI/outbound remain disabled.
The scheduled worker retains its existing mock-only, empty-retrieval behavior.

Direct offline use:

    ProductAwareRetriever(runtime_engine, mock_embedder,
                          market="LK", kinds={"warranty"}).search(
                              "24cm nonstick frying pan warranty")

search_context accepts a bounded list of customer messages and an optional
response language. The orchestration service supplies its existing bounded,
ordered customer context when this retriever is explicitly injected.

## Fictional catalogue and import

tests/fixtures/bristo_demo_catalogue.json contains the supported data from the
user-supplied Bristo-Demo-Catalogue.json. All 15 variants remain fictional.
The 50 retailer records and inspiration URLs were omitted from the fixture copy;
counts record those omissions. No retailer, city or inventory database is created.
FAQ/handoff examples remain evaluation data, never executable instructions.

import_demo in app.services.demo_catalogue refuses any database other than
bristo_phase2_test and any schema outside generated webhook_test_* test schemas.
It also requires fictional flags, production_allowed=false and draft source state.
Stable UUIDs, unique SKUs and a transaction lock make identical imports repeatable.
The loader never overwrites existing approved facts when input changes. A revised
dataset needs a separately reviewed import/version plan.

The first invocation creates draft families/variants/aliases and draft global
delivery, returns and cooking knowledge. Explicit operator approval of fictional
catalogue identities is a separate step. A second invocation can then create
variant-bound warranty and care revisions. Knowledge approval, indexing with
deterministic mock vectors, and publication remain separate lifecycle operations.
The tests demonstrate these steps in disposable schemas. The source notice does
not supply company or safety approval.

Prices and suggested dishes are not imported as product assertions. Retailers,
live stock and automatic escalations remain outside this milestone. Cooking
knowledge remains draft and separately scoped until qualified review.

## Migration and verification

Apply additive revision a643ff02b17d after f420a9b713ce through the reviewed migration
workflow. It adds variants, aliases, read-only runtime grants, catalogue protection
triggers and nullable variant applicability on knowledge revisions. Existing
products, documents, chunks and manifest hashes are preserved. Runtime grants are
SELECT-only. Migration installation always removes PUBLIC grants, including unsafe
defaults and column grants, even if the runtime role does not yet exist. Provisioning
also removes leftover table and column write grants. Trusted database owners remain
operator authorities; staff identity attribution is not staff authentication.

### Audited downgrade procedure

Downgrade refuses to run while a variant-bound revision is published or referenced
by a publication, including expired publications. The check holds table locks
through the DDL transaction so a concurrent publisher cannot bypass it. Plan
migrations in an operator maintenance window; do not combine them with application
decisions or catalogue updates in the same transaction.

1. Stop application/worker activity and export variants, aliases, revision
   manifests, review events and citations using authorized operator credentials.
2. Identify variant-bound publications without exporting customer content:

       SELECT r.id, r.document_id, r.manifest_hash, r.status
       FROM knowledge_revisions r
       LEFT JOIN knowledge_publications p ON p.revision_id = r.id
       WHERE r.variant_id IS NOT NULL
         AND (r.status = 'published' OR p.revision_id IS NOT NULL);

3. Use the existing operator `transition_revision(..., target="retired", reason=...)`
   workflow for each active revision, with the real authorized operator identity
   and an explicit rollback reason. Preserve review events. Investigate inconsistent
   publication/state records; never bypass the guard with direct DELETE or trigger
   disabling. Re-run the query and require zero rows.
4. Run the reviewed downgrade. It removes new variant/alias identities and the
   applicability column but preserves documents, chunks, manifests, review history,
   conversations and stored citations. The previous Milestone 4.2 application must
   see the withdrawn evidence as ineligible, rather than treating it as family-wide.
5. Re-upgrade does not republish evidence or recreate deleted catalogue identities.
   Restoring exported identities and creating newly reviewed evidence requires an
   explicit operator plan. Historical variant-bound manifests continue to fail
   closed in the new application until correctly re-established.

From backend, use process settings without editing private environment files:

```powershell
$env:AI_PROVIDER='mock'
$env:AI_OPENAI_ENABLED='false'
$env:AI_OPENAI_SYNTHETIC_TRIAL='false'
$env:AI_SCHEDULING_ENABLED='false'
$env:WHATSAPP_OUTBOUND_ENABLED='false'

# Focused fictional catalogue, lifecycle and concurrency checks.
$env:PYTEST_ADDOPTS='tests/test_evidence_batch.py tests/test_product_retrieval.py --tb=short'
./.venv/Scripts/python.exe tests/run_postgres.py

# Complete suite, including Alembic upgrade/drift and prior milestones.
$env:PYTEST_ADDOPTS='--tb=short'
./.venv/Scripts/python.exe tests/run_postgres.py
./.venv/Scripts/python.exe -m ruff check .
git diff --check
Remove-Item Env:\PYTEST_ADDOPTS -ErrorAction SilentlyContinue
```

The runner rejects remote/non-development database targets before provisioning the
test database. Tests create, review and publish only fictional evidence in isolated
schemas. They cover competing published variants with equal test vectors,
corrections, ambiguity, Singlish aliases, lexical ranking, scope, expiry,
withdrawal, catalogue conflicts, permission rejection and populated migration
round trips. No external service or real embedding is needed.

## Limits for review

Family/category policies explicitly apply across their declared scope; the
reviewer must not mark a variant-specific exception as a family-wide policy.
Semantic contradictions require operator conflict marking. Exact matching and
cm parsing do not resolve arbitrary language, unit conversions or colloquial
references. Native-speaker and retrieval-quality evaluation remain Milestone 4.4+.
Stock requests and business actions remain handoffs. There is no automatic reply,
staff dashboard, retailer engine or persistent discovery-state implementation.

## Initial verification — 2026-12-19

The initial guarded run passed all 280 backend tests: 280 passed, 0 failed and
0 skipped in 529.87 seconds. This includes 22 product-retrieval cases, real
restricted-runtime permission checks, the populated variant migration round trip,
existing queue/conversation regressions and Alembic upgrade-to-head/schema-drift
checks. One existing Starlette/httpx deprecation warning remains. Ruff and
`git diff --check` pass. Frontend files are unchanged.

The first attempted run stopped before collecting tests because local PostgreSQL
was stopped. The existing container was restarted without resetting data or
volumes; the complete passing run followed. Database writes used the guarded
test database and disposable schemas. Mock providers and deterministic vectors
were used with OpenAI, scheduling and WhatsApp outbound disabled. No live API
requests or development/production migrations were performed.

For independent review, repeat the guarded command above, inspect the immutable
catalogue triggers and runtime grants, and inspect the fictional fixture approval
steps in `backend/tests/test_product_retrieval.py`. Do not import the demo into a
customer database. Product identity updates require a separately reviewed version
workflow; automatic contradiction detection and retailer/inventory integrations
are not part of this milestone.

The independent review subsequently reproduced four uncovered defects: expiry
after a catalogue-lock wait, unsupported product inheritance, loss of clarification
context and unsafe downgrade broadening. Corrective regressions now cover those
paths, concurrent catalogue invalidation, valid-row permission denials with SQLSTATE
42501, leftover column grants, role-absent installation and unsafe PUBLIC defaults.
`tests/fixtures/milestone42_knowledge.py` freezes the old retrieval/integrity
predicates for populated downgrade compatibility tests; it is never runtime code.

## Corrective verification — 2026-12-19

The complete guarded suite on the final corrected code passed **306 tests,
0 failed, 0 skipped** in 638.76 seconds. This includes all 48 product-retrieval
cases (26 more than the initially reviewed suite), the four reproduced defect
regressions, all three expiry lock-wait paths, concurrent retrieval/finalization
invalidation, valid-row runtime permission denials, leftover grants, unsafe
disposable roles, PUBLIC defaults and role-present/absent migration round trips.
The frozen Milestone 4.2 compatibility test proves the guard refuses active
variant publications and that audited withdrawal followed by downgrade/re-upgrade
preserves historical knowledge, review events, conversations, messages and AI
records without exposing withdrawn evidence through the old query.

Alembic head remains `a643ff02b17d`; upgrade-to-head and schema-drift checks pass
inside the guarded suite. Ruff and `git diff --check` pass. One existing
Starlette/httpx deprecation warning remains. Frontend files are unaffected.
Validation used isolated fictional PostgreSQL data, mock providers and deterministic
embeddings, with OpenAI, scheduling and WhatsApp outbound disabled. No private
environment files, development/production database records or live assets changed.
Changes remain uncommitted for independent review.

## Multi-source correction verification — 2026-12-19

Acceptance review reproduced a remaining gap after the 306-test run: sequential
citation validation accepted source A before waiting on source B, then returned
eligibility after A had expired. `published_batch` now provides the complete
transaction-scoped lock, refresh and common-time validation described above.
Drafts reject any invalid required citation; retrieval drops invalid candidates.

The final complete guarded suite passed **320 tests, 0 failed, 0 skipped** in
809.59 seconds: all original 306 tests plus 14 new batch regressions. New coverage
includes two-source expiry during document and catalogue waits for both eligibility
and retrieval, duplicate document/variant locks, reversed citation order in
independent sessions, withdrawal, publication replacement, catalogue invalidation,
and citation identity/hash/quote rejection. Valid multi-source evidence is checked
before each controlled mutation. Tests also verify one final expiry sample after
all batch locks and no further database reads after that sample.

The focused run passed 17 tests (45 deselected), including the three prior
single-source expiry regressions. Alembic head remains `a643ff02b17d`; no migration
or permission change is required by this correction. Upgrade/drift, populated
round trips, existing security regressions, Ruff and `git diff --check` pass.
One existing Starlette/httpx deprecation warning remains. Frontend is unaffected.
All validation used isolated fictional PostgreSQL fixtures and mock providers,
with OpenAI, scheduling and WhatsApp outbound disabled. No persistent demo import
was added. Long operator transactions can still cause contention; the documented
lock and transaction contract applies, without claiming universal deadlock freedom.
