# Development-only OpenAI trial boundary

The optional `AI_OPENAI_SYNTHETIC_TRIAL` flag defaults to `false`. Mock remains
the default provider. Existing ordinary OpenAI processing is unchanged when this
flag is off; this boundary is not a general production data-loss prevention system.

## Required configuration

For a separately authorized trial, use `APP_ENV=development`, `AI_PROVIDER=openai`,
`AI_OPENAI_ENABLED=true`, `AI_OPENAI_SYNTHETIC_TRIAL=true`, `AI_MAX_ATTEMPTS=1`,
and `WHATSAPP_OUTBOUND_ENABLED=false`. Configure a verified `OPENAI_MODEL` and
provide `OPENAI_API_KEY` privately. No embedding model is needed for this trial.
Existing timeout/output limits apply. Never put keys in commands, source, logs or
reports. No private environment file is changed by the implementation.

## Exact reviewed fixture

`app/services/openai_trial.py` is the versioned content allowlist. Its only accepted
message is exactly:

> This is a fictional test conversation. Please tell me about the imaginary Moonberry sample. No real customer, product or order is involved.

The source must be inbound, marked test data, and have null `provider_scope` and
`external_id`. Its open conversation, identity and customer must also be marked
test data. The customer display name must be `FICTIONAL OPENAI TRIAL` and preferred
language `en`. The identity must use channel `website` and both account/external
identifiers `openai-fictional-trial-v1`. It must be the customer's only identity,
with exactly one conversation and exactly one message of any direction or timestamp.
No existing AI processing record is accepted. All extra history, even flagged
fictional history or internal notes, is rejected. No fixture is automatically
created and no existing record is repaired, relabeled, deleted or reset.

These exact bytes establish fictional content independently of Boolean flags.
Arbitrary text cannot be approved merely by setting `is_test_data=true`. Use an
isolated fictional dataset and an explicitly reviewed fixture creation procedure
before any paid trial. Do not repurpose or edit a real customer's conversation.

## Request and persistence boundaries

The existing manual command remains `python -m app.services.ai_draft <message-uuid>`.
When trial mode is enabled, its configuration and database provenance checks run
before the durable processing claim. Source/parent locks protect that snapshot.
The adapter then checks the exact serialized context, analysis instructions and
schema against a one-use authorization. Later changes cannot add text to the
authorized request. No names, identifiers or knowledge are included in the request.
Database changes after the claim cannot retroactively change the sent snapshot.

The trial always uses `EmptyRetriever`; no corpus query, indexing, embedding or
composition takes place. Direct use of the normal adapter in trial mode without
database authorization is blocked. The HTTP boundary rejects embedding/composition
requests and consumes authorization before the first HTTP attempt. Retries must
be disabled by `AI_MAX_ATTEMPTS=1`. Thus each accepted manual run has at most one
potentially paid request, including timeout/rate-limit failures. A timeout can
still mean the provider processed that single request.

Durable claims retain the existing duplicate/concurrency protections. A second
trial on the same message fails closed, including after a failure or interrupted
run. All results still require human review, and no outbox row is created. No
webhook trigger, approval UI, notification workflow or sending integration is added.

Orchestration now distinguishes initial admission from finalization. Admission
still rejects every existing processing record. The trial finalization callback
rechecks all fixture restrictions and accepts only the claim identifier created
by that invocation; it never rearms HTTP authorization. Existing worker callbacks
still verify ownership at both stages. Offline success, timeout and rate-limit
regressions cover one request, durable outcomes, mandatory review and rejection
of a second run. This correction does not authorize a live trial.

## Offline validation

Provider tests use synthetic credentials and injected `httpx.MockTransport`, not
real OpenAI requests. PostgreSQL tests use the existing generated-schema isolation
and restricted runtime role through `python tests/run_postgres.py` from `backend`.
That runner provisions/migrates only the guarded local test database; no new
migration or privilege change is required by this feature.

Before a live trial, require passing provider and database regression tests,
review the fixture and model's Responses/structured-output compatibility, verify
account access and privately supplied configuration, and explicitly authorize the
single paid request. This implementation does not verify current model availability,
pricing, retention policy or multilingual quality. Keep the flag disabled until
those checks are complete. Never interpret a review-required draft as permission
to send a WhatsApp message.

## Verified results (2026-12-15)

- Focused offline provider/trial unit selection: 34 passed, 17 PostgreSQL cases
  deselected, zero failed or skipped.
- Existing guarded full runner: 174 passed, zero failed or skipped, in 204.94
  seconds. Includes all 33 new trial cases and existing AI/WhatsApp regressions.
- Ruff lint, formatting checks and `git diff --check` passed.
- One existing Starlette/httpx deprecation warning remains.
- The existing local PostgreSQL container was started with its existing volume
  for validation. No application fixture was created, no private environment file
  was edited, and no live OpenAI or Meta request was made. No model availability
  or live structured-output compatibility claim is made by these offline tests.

## Prepared isolated fixture (2026-12-15)

A server-side count-only audit found zero eligible fixtures in `bristo_local`;
no existing customer message bodies were returned or printed.

- Dedicated local database: `bristo_openai_trial_20261215_5f18dcd9`.
- Inbound message UUID: `275ec837-d213-437d-a954-d8c402c9707e`.
- Exactly one fictional customer, website identity, open conversation and message.
- Zero AI processing records, knowledge documents/chunks and WhatsApp outbox rows.
- The exact allowlisted message and metadata above were used, with every test flag
  true. The runtime role remains `bristo_runtime` with no elevated role flags.
- The new database was created from empty `template0`, with pgvector and the current
  ORM schema; no Alembic migration was run or stamped. It is a standalone local
  trial fixture database, not a production or migration-validation database.
- The reusable `validate_fixture(session, source)` check passed before and after
  fixture commit under the restricted runtime role, with HTTP explicitly blocked.
  This function does not enable providers or create AI processing records.
- Offline unit selection: 36 passed, 17 PostgreSQL cases deselected; separate
  disabled-WhatsApp/recipient guard: 1 passed, 28 deselected. Zero failures/skips.
  Lint and formatting passed. The previously reported 174-test full suite was not
  rerun for fixture preparation. The existing dependency warning remains.

The private environment and default database connection were not changed: Mock is
selected, and OpenAI, trial mode and outbound WhatsApp remain disabled. A later
authorized trial must explicitly target this isolated database using privately
supplied runtime connection configuration. Do not run the draft CLI now: it would
consume fixture freshness once a processing record is created. Model/schema
compatibility, private credentials and explicit authorization for the single paid
request remain prerequisites. No live API call or existing-customer modification
was made during preparation.
