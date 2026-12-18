# Milestone 4.2 — verified business knowledge

KnowledgeDocument remains the stable source identity. KnowledgeRevision is a frozen
content and applicability snapshot. Existing KnowledgeChunk IDs remain valid and
new chunks reference their revision. Legacy chunks have NULL revision_id and are
excluded from retrieval. Existing approved documents are never auto-published.

## Lifecycle and authorization

Use create_revision and transition_revision from app.services.knowledge_lifecycle
with a separate authorized operator SQLAlchemy Session. The caller owns the
transaction. Each transition requires an existing StaffUser identity and a bounded
reason. These identifiers provide audit attribution; possession of a staff UUID
does not grant database privileges. No administrative HTTP endpoint is provided.

Normal runtime credentials have SELECT on evidence tables, with table and column
write grants revoked. Runtime cannot approve, publish, retire, forge revisions,
change chunks or erase review events. The migration installs invoker database
triggers protecting revision snapshots, chunk content and review events. The
operator connection requires explicit evidence write rights and staff/catalog
read rights. Use migration credentials only for schema installation. Provision
a separate least-privilege operator account before enabling a staff interface.

Transitions are draft -> in_review -> approved -> published -> superseded/retired.
Draft/review/approved revisions can also be retired. Superseded revisions can be
retired. Editing always calls create_revision, producing new chunks and a new hash.
Approval stores the canonical manifest hash, reviewer and database timestamp.
The manifest binds ordered content, source title, source storage checksum when
present, provenance, market, language, dates and product/category applicability.
Operator reasons must contain administrative context only, never customer text
or credentials. Approved content cannot be edited or deleted in place.

Publication requires matching approval, an intact manifest, completed consistent
embeddings, current effective dates and no reviewer-identified conflict. For
replacement, supply expected_publication=<currently published revision UUID>.
A document lock serializes transitions; only one concurrent compare-and-replace
can succeed. Supersession, pointer replacement and both audit events commit
together. Withdrawal transitions the published revision to retired and removes
the pointer in the same transaction. Preserve revision and chunk records.

## Operator workflow

1. Apply migration f420a9b713ce after bc84a83c1fe2 using migration credentials.
   Upgrade is additive. Follow the existing private migration configuration
   procedure. Keep runtime, operator and migration credentials separate.
2. In an operator transaction create a KnowledgeDocument and create_revision with
   explicit scope, UTC effective dates, provenance and bounded chunks.
3. In a new transaction submit in_review, then approve after actual staff review.
4. Call index_document(operator_engine, document_uuid, embedding_provider).
   This performs provider I/O outside transactions and rechecks snapshots before
   writing. In development use MockEmbeddingProvider with deterministic vectors.
   Indexing selects approved revisions; published historical vectors are retained.
5. Publish in an operator transaction. Supply the expected publication UUID when
   replacing a revision. Commit only after all intended changes succeed.
6. Retrieve with PgvectorRetriever(runtime_engine, embedder, market=..., language=...,
   product_id=..., category_id=..., kinds={...}). Unknown scopes fail to match
   product-specific evidence. Default market is fictional, language en.
7. Withdraw through transition_revision(..., "retired", reason). Retrieval after
   commit excludes it. Inspect lifecycle state and review events by UUID; avoid
   dumping source/customer text to terminal logs.

Revisions support product, instructions, warranty, returns, delivery, care and
cooking knowledge. Cooking must be explicitly retrieved alone; it cannot share a
retrieval scope with product safety instructions. Product/category applicability
uses existing catalog IDs. There is no inventory, retailer or variant engine.

## Retrieval, citations and eligibility

Only published pointers with valid approval and dates enter semantic search.
Every candidate is checked against the complete manifest, source availability
and all chunk embedding hashes. Similarity scores remain relevance estimates.
Existing citations retain document/chunk identity; new citations also record
revision ID and manifest hash. Old citations without revision provenance fail
review eligibility, while remaining stored for audit.

The supported operator workflow uses an exclusive transaction advisory lock per
document. Finalization/review uses a shared lock on that key while checking
publication and evidence. This permits runtime SELECT-only privileges without
granting UPDATE merely to take a PostgreSQL row lock. Hold the existing source,
conversation and claim locks through a future approval decision transaction.
Use one document lifecycle operation per operator transaction. Direct SQL by a
trusted DBA can bypass application locking and is outside the supported workflow.

Publication withdrawal or replacement invalidates future review eligibility of
drafts citing the old revision. Provider requests already started cannot be
retracted. All generated results still require human review; no drafts enter the
WhatsApp outbox.

## Isolated fictional fixtures and verification

From backend, with mock AI and OpenAI/outbound disabled, run:

    ./.venv/Scripts/python.exe tests/run_postgres.py
    ./.venv/Scripts/python.exe -m ruff check .
    git diff --check

For a focused run set PYTEST_ADDOPTS=-k knowledge_lifecycle in the process
environment before the guarded runner. Clear that variable for the full suite.
Tests create disposable webhook_test_* schemas in bristo_phase2_test, use real
bristo_runtime connections for permission checks and separate operator connections
for fictional reviews. Fixtures cover a fictional non-stick 24cm pan, cleaning,
warranty, delivery, returns, cooking, replacements, withdrawals, conflicts and
expired evidence. Every scenario is development data, not a Bristo business fact.
No fixture command writes into bristo_local.

The migration round-trip test preserves populated legacy documents and chunks.
Downgrade removes the new revision/publication/event data and revision references,
while keeping existing document/chunk rows. Export audit history before any
real rollback. The new lifecycle itself preserves historical evidence.

## Limitations and final review gates

Conflict identification is an explicit reviewer decision in the manifest.
Semantic conflict detection, structured product discovery and language quality
evaluation belong to later milestones. Reviewed content accuracy remains a
business responsibility. Approval is not a guarantee of translation or safety
accuracy. Native-speaker and qualified safety review are required for real data.

Operator roles are trusted administrative writers. Triggers preserve snapshots
and events; they are not an authorization system for a future staff dashboard.
Future staff RBAC must bind the authenticated actor to transition requests and
restrict database capabilities. Independent ownership writers still need the
Milestone 3 generation trigger before takeover/approval activation.

No real business corpus, customer data, real embeddings or external services were
used. Scheduling remains disabled by default, provider mock, and OpenAI and
WhatsApp outbound disabled. Runtime queue RLS and worker fencing are preserved.

## Validation record

The final guarded backend run completed with 239 passed, zero failed and zero
skipped (one existing Starlette/httpx deprecation warning), in 303.97 seconds.
This includes 22 new lifecycle cases, the existing unit tests, PostgreSQL runtime
permission tests and Milestones 1-3 regressions. Populated knowledge migration
downgrade/upgrade cycles, upgrade-to-head and Alembic schema drift checks passed.
Ruff and git diff --check passed. Frontend files were unaffected and frontend
checks were not rerun. All embeddings and provider responses were mocked.


## Corrective security and clock behavior

A database trigger protects storage objects with purpose knowledge, including
deleted objects and rows referenced by a knowledge document or revision manifest.
Runtime cannot insert, alter, soft-delete, resurrect, reclassify or physically
delete these objects. Non-knowledge uploads retain the existing runtime behavior.
TRUNCATE remains outside the runtime grants. Knowledge source uploads now require
the authorized operator connection; the development upload endpoint cannot act as
a knowledge administration API.

Both the frozen migration installer and provisioning reject unsafe runtime
ownership of evidence/storage tables, superuser, BYPASSRLS, CREATEROLE, CREATEDB
and role membership. Operators must repair ownership or privileges separately
before rerunning installation. Revocation removes leftover column write grants.

Publication samples clock_timestamp after acquiring its locks. Retrieval and
review eligibility recheck the current pointer, revision status and effective
dates using database wall-clock time under the shared evidence lock. Transaction
start time does not extend an evidence validity window. Retrieval candidates
are revalidated after selection, so a withdrawal committed before lock acquisition
removes the candidate. A decision holding a shared lock serializes with supported
withdrawal until its transaction ends.

Legacy unversioned chunks retain their previous authorized DELETE behavior.
Versioned chunks and review events remain protected. Administrative superusers
can override database protections and remain trusted. Independent direct SQL by
an authorized DBA must follow the same locking protocol to coordinate with
application decisions.

Corrective validation completed with 258 distinct backend/PostgreSQL tests passed,
zero failed and zero skipped across runs. The complete run passed 254 tests and
encountered four Windows temporary-directory setup errors; all four passed with
the required directory access. The last storage-TRUNCATE revocation hardening
was followed by two passing targeted regressions covering leftover grants and
populated migration round trips. All 19 new security/clock cases passed.
Ruff and git diff --check passed. The existing Starlette/httpx warning remains.
