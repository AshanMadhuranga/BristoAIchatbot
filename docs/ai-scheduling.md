# Inbound AI draft queue

Enable AI_SCHEDULING_ENABLED in the backend environment only when incoming messages should create draft jobs. The default is false. The webhook schedules newly inserted messages in its existing batch transaction. Enabling scheduling does not backfill older messages. Disabling it pauses new scheduling and new worker runs. Already claimed work may finish.

Use the existing runtime-role grant procedure before enabling the flag on an existing installation. The runtime role needs SELECT, INSERT and column-level UPDATE on integration_jobs for status, attempts and updated_at and failure_reason. Apply migration e827db39ac12 using migration credentials before enabling scheduling. No new database role is required.

From the backend directory, run a single bounded drain with the project Python environment:

    python -m app.services.ai_worker --limit 10

The limit is 1 through 100 and includes claims handled during recovery. Start a new drain to continue. Use AI_PROVIDER=mock, AI_OPENAI_ENABLED=false, AI_OPENAI_SYNTHETIC_TRIAL=false and WHATSAPP_OUTBOUND_ENABLED=false. The worker uses empty retrieval and persists review-required results through the existing orchestrator. Nothing launches it from the webhook.

## Recovery

Each claim locks one eligible queue row with SKIP LOCKED, increments its attempt number and commits. The orchestrator checks ownership under lock before creating its unique source processing record. Provider work happens after that transaction commits.

A new drain can inspect a running queue entry after its 16-minute lease. Without a processing record, it can claim once more (two claims total). An existing completed record reconciles to succeeded. A failed or uncertain record reconciles to failed. An expired running processing claim is quarantined using the existing 15-minute orchestration policy. A fresh processing claim gets time to finish. Provider timeouts and uncertain calls have no automatic retry.

Operators can inspect status and error codes without reading message bodies:

    SELECT j.id, j.status, j.attempts, j.updated_at, j.failure_reason,
           p.status AS processing_status, p.error_code
    FROM integration_jobs AS j
    LEFT JOIN ai_processing AS p
      ON j.idempotency_key = 'whatsapp_ai_draft:' || p.source_message_id::text
    WHERE j.integration = 'whatsapp_ai_draft'
      AND j.status IN ('running', 'failed')
    ORDER BY j.updated_at;

Run another bounded drain for eligible recovery. Investigate terminal failures manually. Preserve processing claims and attempt counts during investigation. The generic queue identifies its source by a unique namespaced UUID key. A missing source fails closed. No customer text, provider payload or contact address is stored in the queue.


Runtime access is enforced by PostgreSQL row-level security. A restrictive policy limits
all runtime operations to canonical AI UUID keys. Inserts additionally require a pending,
zero-attempt job referencing an existing inbound WhatsApp message. Prior table and column
grants are revoked before narrow grants are applied. Runtime must have no superuser,
BYPASSRLS, inherited role membership or queue ownership. Other integration roles retain
their existing ACL-based access. No SECURITY DEFINER functions are introduced.

Recovery and ownership transactions use SET LOCAL lock_timeout = '2s'. Lock contention
rolls back the claim transaction and stops the drain without provider work. Retry the drain
after resolving contention. Queue-only failure reasons are invalid_identifier,
missing_source and claims_exhausted. Existing processing error codes remain in ai_processing.


Security migration compatibility requires explicit grants for integration consumers.
Installation fails with a sanitized error if PUBLIC has table or column privileges.
An administrator must first grant each legitimate consumer its required privileges
directly and revoke the corresponding PUBLIC grants. The installer does not silently
remove a consumer's access.

Installation also refuses unknown existing RLS policies, an existing default-deny RLS
table, or an incompatible other_integrations policy. Such installations require an
administrator-reviewed policy plan. A fresh ACL-only installation gets a consumer
policy preserving explicit grants. Reinstallation accepts only the recognized compatible
policy layout. Existing consumer policies are never silently widened.

Revision e827db39ac12 contains its own frozen installer and safety validation. The
application installer is separate. Upgrade and downgrade support installations where
the runtime role is absent. When present, downgrade retains RLS and source validation
while removing only failure_reason storage. Re-upgrade restores that storage.

Malformed legacy job keys are deliberately invisible to runtime RLS queries and workers.
Authorized database administrators must inspect these rows privately, using identifiers
and lifecycle fields only. The worker's invalid_identifier reason is defensive handling;
it is not an administrator repair mechanism. Never reset a durable processing claim
to retry an uncertain provider operation.
