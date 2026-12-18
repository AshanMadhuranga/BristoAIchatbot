Current knowledge publication and retrieval behavior is documented in [Milestone 4.2](knowledge-lifecycle.md). Legacy document approval alone no longer enables retrieval. Earlier validation records below describe their original revision.

# Phase 4A — multilingual AI foundation

Date: 2026-12-13. Work remains on the existing `feature/multilingual-ai-foundation`
branch, which had a clean working tree at inspection. No branch changes, commits,
pushes, deployments, Meta changes, real OpenAI calls or real customer messages were
performed. No dependency was added or upgraded. All knowledge in tests is fictional
and confined to generated test schemas; no company data was imported.

## Architecture

Existing FastAPI/SQLAlchemy/PostgreSQL, `Message`, `Conversation`, customer language
preference, `KnowledgeDocument` approval metadata and `KnowledgeChunk` are reused.
The existing outbox and workers are preserved. pgvector was installed but previously
had no embedding column or semantic retrieval implementation.

```mermaid
flowchart LR
  Operator[Explicit local message-ID command] --> Claim[Durable AIProcessing claim]
  Claim --> Context[Bounded conversation snapshot]
  Context --> Analysis[Provider language and intent analysis]
  Analysis --> Gate[Clarify or hand off sensitive requests]
  Analysis --> Retrieve[Approved-only pgvector retrieval]
  Retrieve --> Draft[Structured extractive draft]
  Draft --> Validate[Validate citations and recheck approval/content]
  Gate --> Store[(Review-required AIProcessing result)]
  Validate --> Store
  Provider[Mock or disabled-by-default OpenAI adapter] --> Analysis
  Provider --> Draft
```

There is **no write or dispatch path to WhatsAppOutbound**, no automatic webhook trigger and no AI or
manual-send HTTP endpoint. The local command prints only the processing ID/status,
not customer content. A `human_handoff` outcome is a recommendation for staff review;
it does not claim a staff member was notified or create an assignment/ticket.

## Provider abstraction and configuration

`AIProvider` exposes `analyze(context, preferred_language)` and
`compose(context, response_language, sources)`. Typed `Understanding`, `Draft`,
`Citation` and `ProviderResult` contracts separate semantic analysis, draft output
and optional usage counters. `EmbeddingProvider.embed(text)` is separately injectable.
`Retriever.search(query)` returns document/chunk identifiers, title, content hash,
source text and cosine similarity metadata. `MockAIProvider` and
`MockEmbeddingProvider` supply explicit scripted fixtures with no network calls.
The default mock returns low-confidence unknown language and a safe clarification;
it is not a pretend offline language classifier.

OpenAI adapters reuse installed httpx and call fixed HTTPS endpoints `/v1/responses`
and `/v1/embeddings`. The Responses request uses a strict JSON schema, no tools,
bounded output tokens and `store:false`; incomplete/refused/malformed output is
rejected. Pydantic validation is followed by application grounding and safety checks.
Embedding output must contain exactly 1536 finite, bounded numeric components and
have nonzero magnitude. A model that supports the configured API/schema/dimensions
must be selected before any real trial; no default model or API key is hardcoded.

| Variable | Default / meaning |
| --- | --- |
| AI_PROVIDER | `mock`; local command accepts `mock` or explicitly enabled `openai` |
| AI_OPENAI_ENABLED | `false`; adapter refuses network access without this gate |
| OPENAI_API_KEY | Unset; server-side SecretStr, never part of output/logs |
| OPENAI_MODEL | Unset; configurable Responses model supporting structured output |
| OPENAI_EMBEDDING_MODEL | Unset; embedding model supporting 1536 dimensions |
| AI_TIMEOUT_SECONDS | 20; configurable 1–60 seconds per HTTP operation; connect capped at 5 seconds |
| AI_MAX_ATTEMPTS | 2; configurable 1–3 total attempts per provider operation |
| AI_MAX_OUTPUT_TOKENS | 1500; configurable 256–4096 |

Timeouts, transport errors, HTTP 429 and server errors receive bounded exponential
delays (1 then 2 seconds at the maximum attempt setting). Authentication, invalid
requests, invalid response content and refusals are not retried. Responses are
sanitized into static error codes. TLS verification stays enabled, redirects and
environment-proxy inheritance are disabled. Retry timeouts may incur duplicate
provider computation/charges; no external business side effect is involved. Usage
captures returned successful-call input/output counts separately for analysis,
query embedding and generation. It does not estimate usage for failed/ambiguous attempts.

Official OpenAI documentation was reviewed for
[structured output and refusal handling](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses)
and [embedding requests](https://developers.openai.com/api/reference/resources/embeddings/methods/create).
Schema adherence is not a factuality guarantee, hence the separate grounding checks.

## Language handling

Supported labels are `en`, `si`, `ta`, `si-Latn` (romanized Sinhala), `si-en`, `ta-en`
and `unknown`. The provider analyzes whole conversational text, not a local keyword
list. Unicode is retained in database/context/provider serialization. Explicit
customer language requests take priority over stored preference; otherwise a valid
stored preference takes priority over detected language. Processing does not silently
rewrite the customer's saved preference. Unknown language or confidence below 0.7
produces clarification. Confidence is provider-reported, not independently calibrated.

Localized English/Sinhala/Tamil/romanized Sinhala fallback messages are deterministic.
Mixed-language outcomes combine native and English fallbacks. Native-script answers
are supported when appropriate approved source excerpts exist. The provider is asked
to select evidence in the requested language; the foundation does **not** freely
translate facts or generate novel business assertions. Excerpts preserve their source
language. Native-speaker review of wording and real-model evaluation are outstanding.

Offline tests cover Sinhala/Tamil Unicode, English, both mixed-language forms,
romanized Sinhala, preferred-language preservation and explicit switches. These
tests prove orchestration/contracts and text preservation, **not real model language
accuracy**. Scripted results are clearly test doubles. No live model was evaluated.

## Context, processing and safety

Processing requires an existing inbound message. Context is limited to that same
conversation, up to seven preceding messages of at most 1000 characters each plus
the latest message (maximum 4000 characters). Larger latest messages produce a safe
clarification without a provider call. Ordering is by creation time and UUID for
deterministic ties. Internal notes, future messages and unsent outbound records are
excluded. Sent/delivered/read outbox messages may contribute conversational context;
history is never accepted as authoritative business knowledge. Names, phone identity
metadata and staff details are not added to the provider payload, although customer
free text can itself contain personal data.

`AIProcessing.source_message_id` is unique. A source-row lock and transaction commit
claim processing before provider work. Concurrent callers return the same running
record without another AI call. Completed and failed jobs are not automatically
reprocessed. A running claim older than fifteen minutes becomes `uncertain` when
explicitly inspected again through processing; it is not automatically retried.
Unexpected crashes or failed result commits retain the claim for operator review.
No database transaction spans external provider I/O.

Structured outcomes:

- `answer`: only exact excerpts from approved, relevant retrieved chunks. The model's
  text must equal its cited excerpts joined by blank lines. Unknown sources, invented
  text (including prices), altered quotes and a mismatched response-language label
  are rejected. A localized source-introduction is added deterministically.
- `clarification_required`: ambiguous/low-confidence language or intent, or oversized
  latest input. The actual clarification text is a safe localized template.
- `human_handoff`: provider-classified price, stock/availability, orders, policies,
  refunds, complaints, sensitive matters or unsupported requests bypass generation.
- `insufficient_knowledge`: no suitable source or evidence withdrawn/changed during
  processing. No product facts are invented to fill the gap.
- `provider_error`: typed provider failure or invalid/ungrounded output. Persisted
  errors contain only static codes, never raw API errors or model input.

All results have `requires_review:true`. The source message hash and each citation's
approval/content are rechecked before draft persistence. The runtime has read-only
knowledge access, so approval checks are reads rather than row-locking writes.
A draft is a historical snapshot, not proof that approval remains valid later:
any future approval/send workflow must revalidate sources immediately before release.
Prompt injection is constrained through data/instruction separation, no model tools,
excerpt validation and mandatory review; semantic relevance and intent classification
still require evaluation and cannot be guaranteed by a prompt alone.

## Knowledge retrieval and indexing

Nullable `embedding`, `embedding_model` and `embedding_hash` columns extend existing
knowledge chunks. A minimal SQLAlchemy type binds `public.vector(1536)`; SQLite only
uses a TEXT fallback for existing unit tests. PostgreSQL tests exercise the real
pgvector cosine-distance operator. No extra pgvector Python package is necessary.
The extension remains the previously installed version; it was not upgraded.

Retrieval requires an approved document with approver/time metadata, non-withdrawn
storage when attached, a matching embedding model and a fresh SHA-256 content hash.
Exact cosine search examines at most 20 candidates, retains up to three sources
above the default 0.75 threshold and returns scores/source identifiers. Chunks over
2000 characters are not returned. The threshold is injectable, not a calibrated
relevance guarantee. A missing eligible corpus returns no sources without an
embedding request. Stale hashes, wrong model spaces and missing evidence fail closed.
Many stale candidates could crowd out valid results within the 20-candidate cap;
reindex reviewed changes rather than relying on stale vectors.

`index_document(engine, document_id, embedder)` is an explicit operator function,
not an ingestion endpoint. It indexes 1–100 already-approved chunks (each <=2000
characters), embeds snapshots outside transactions and atomically writes vectors
only after approval/content rechecks. Runtime cannot write chunks or approve
documents; indexing requires a separate authorized operator connection. This phase
adds neither an approval UI nor an automatic file ingestion pipeline. No approved
Bristo corpus was loaded. Test approvals are fictional and temporary.

The search design follows the [pgvector cosine-distance interface](https://github.com/pgvector/pgvector).
No ANN index was added for an empty/small foundation corpus. Corpus growth requires
measured retrieval/latency evaluation before choosing index/tuning parameters.

## Database changes and permissions

Additive migration **12aae8e740bd**, after **3d926027ee34**:

- Creates `ai_processing`: unique inbound source reference, processing/outcome
  constraints, source hash, provider/model, structured result, optional usage,
  sanitized error code and timestamps.
- Adds the three nullable embedding columns to `knowledge_chunks`. Existing
  documents/chunks remain unchanged and unindexed until an explicit approved action.

The downgrade removes only this phase's table/columns, but would discard recorded
drafts/embeddings; it was not run against existing databases. No data reset or volume
operation occurred. Runtime grants add SELECT/INSERT/UPDATE on `ai_processing` and
SELECT on `knowledge_chunks`. No DELETE, knowledge-write, approval or elevated role
privileges were added. Existing migration credential separation is preserved.

## Local setup and testing

Keep defaults (`AI_PROVIDER=mock`, `AI_OPENAI_ENABLED=false`) and existing WhatsApp
sending disabled. From `backend`:

```powershell
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m app.services.provision_runtime
./.venv/Scripts/python.exe -m alembic current
./.venv/Scripts/python.exe -m alembic check
./.venv/Scripts/python.exe tests/run_postgres.py
./.venv/Scripts/python.exe -m ruff check .
./.venv/Scripts/python.exe -m pip check
```

The guarded runner uses separate `bristo_phase2_test`; new fixtures reuse the existing
generated-schema isolation and restricted runtime role. Administrative fixtures create
only fictional review metadata. Provider HTTP calls use MockTransport and embeddings
use explicit test vectors; tests need no OpenAI key. Existing Phase 3A real loopback
HTTP tests remain local. New test files can be run individually; PostgreSQL tests
require the guarded runner's test environment to avoid intentional skips.

An explicit local draft command is available for an existing approved synthetic
inbound message ID:

```powershell
./.venv/Scripts/python.exe -m app.services.ai_draft <message-uuid>
```

Default mock processing safely produces clarification and persists a record. It
does not claim to understand arbitrary text offline. Real OpenAI configuration would
require explicit egress approval and suitable models; it is not needed for this phase.
Never point the CLI at live customer messages as part of local testing.

From `frontend`: `npm.cmd test`, `npm.cmd run lint`, `npm.cmd run build`.

## Validation record

- Baseline backend: **81 passed, 0 failed, 0 skipped**, one existing Starlette/httpx
  deprecation warning, using `./.venv/Scripts/python.exe tests/run_postgres.py`.
- Focused adapter tests: **18 passed** using `python -m pytest tests/test_ai_provider.py
  -q -p no:cacheprovider`; mocked structured output, authentication/rate/server errors,
  retries, timeouts, refusal/incomplete/malformed output, embedding validation and gate.
- Full final backend: **133 passed, 0 failed, 0 skipped**, one existing Starlette/httpx
  warning, in 126.09 seconds using `python tests/run_postgres.py`. This includes 52
  new AI/provider/retrieval cases plus all 81 existing cases; the focused 18 are a
  subset of this total, not additional tests.
- Frontend: **4 passed, 0 failed, 0 skipped**; ESLint, TypeScript and Vite build passed.
- `python -m ruff check .` and `python -m pip check` passed.
- Generated migration with `python -m alembic revision --autogenerate -m ai_foundation`,
  inspected and corrected the generated custom-type import, applied local upgrade,
  reran role provisioning, and passed `python -m alembic check` (no drift).
- No real provider, real multilingual quality evaluation, visual-browser review,
  dependency vulnerability audit or production benchmark was performed.

Final verification commands also included `git diff --check`, repeated idempotent
runtime provisioning, `python -m alembic current`, `python -m alembic check` and
read-only configuration/role/schema queries. Both local databases are at
`12aae8e740bd`, pgvector is 0.8.7, and no generated test schemas remain. The runtime
is `bristo_runtime`, all five elevated role flags are false, and it cannot UPDATE
knowledge chunks. The application database has zero AI processing records; all AI
exercise was isolated test data. OpenAI and WhatsApp gates remain false and the
configured AI provider remains `mock`.

## Security findings and remaining gates

Targeted implementation review only; this is not a full security audit.

- Confirmed controls: default-disabled external AI, no public AI endpoint, no outbox
  coupling, SecretStr key, sanitized errors, bounded context, no model tools, strict
  source validation and read-only runtime knowledge access. Existing WhatsApp send
  gate and restricted role are preserved.
- Potential high confidentiality risk if real customer text is later sent externally:
  free-text history can contain personal data. Review consent, data minimization,
  retention and provider-account settings before enabling the adapter. `store:false`
  is not a claim of zero provider retention.
- Potential medium answer-quality risk: language/intent/confidence and excerpt
  relevance can be wrong even with a valid schema. Require native-speaker evaluation,
  approved multilingual knowledge and human review; do not connect this foundation
  directly to automatic sending. Exact excerpts prevent newly invented factual prose,
  but cannot prove an approved source is correct/current or relevant to every question.
- Existing production gates remain: real staff authentication/RBAC, deployment
  secret isolation, server/proxy log handling, retention/backups and unresolved fresh
  dependency vulnerability assessment. No credentials or TLS trust settings were
  weakened to bypass these gates.

## Next milestone and local completion scope

Recommended next phase is **Phase 4B: approved multilingual knowledge ingestion and
evaluation**. Prioritize source ownership/approval/revocation workflows, chunk quality,
native-speaker fixtures (including romanized/mixed text), retrieval thresholds and
factuality/prompt-injection evaluations. Then add an authenticated draft-review UI
and explicit approval boundary before considering any AI-to-outbox integration.
No subsequent phase or live service connection is authorized by this recommendation.

**Phase 4A is locally complete with no failing tests or local migration blockers.**
The implementation is a conservative foundation: extractive drafts and localized
fallbacks, not unrestricted multilingual paraphrasing, a complete RAG ingestion
platform, automatic staff routing or a production chatbot. Live-model behavior and
knowledge quality remain unverified until a separately approved evaluation.

## Files

Created:

- `backend/app/integrations/ai.py`, `openai_ai.py`
- `backend/app/models/vector.py`
- `backend/app/services/ai_orchestration.py`, `ai_draft.py`, `knowledge_retrieval.py`
- `backend/migrations/versions/12aae8e740bd_ai_foundation.py`
- `backend/tests/test_ai_provider.py`, `test_ai_postgres.py`
- `docs/phase4a.md`

Modified:

- `backend/app/core/config.py`
- `backend/app/models/domain.py`
- `backend/app/services/provision_runtime.py`
- `backend/.env.example`
- `README.md`, `docs/architecture.md`
