# Conversation sequencing

The webhook increments the conversation counter under a PostgreSQL row lock after
deduplication. Message, counter and scheduled job commit together. Within a
conversation, current-message selection and history use the same PostgreSQL ordering
expression, including for existing rows. The provider instant is effective through
exactly five minutes after database receipt (inclusive). Missing or later instants
use receipt time. Older provider instants keep their original order, regardless of
delivery delay. Raw provider timestamps remain available for audit. Equal effective
instants use acceptance sequence, then UUID; legacy NULL sequences sort as zero.

Database receipt uses PostgreSQL transaction start time. If two transactions start
in one order but gain the account lock in the reverse order, two missing-timestamp
messages can sort differently from their acceptance sequences. Receipt time wins;
sequence breaks ties. A provider clock up to five minutes fast can still temporarily
lead legitimate later corrections within that tolerance.

The processing row references the source message, records its content hash and
captures the ownership generation. Use set_staff_owned inside a transaction for
both takeover and release. Each actual transition increments the generation.
A handoff recommendation alone does not transfer ownership.

A completed processing record is historical evidence. Use eligible_for_review in
a fresh transaction immediately before a future approval or dispatch decision.
Keep its conversation lock until committing the corresponding decision.
Recheck at dispatch even if approval previously succeeded. Eligibility requires
an open AI-managed conversation, matching generation and source hash, a successful
result and the current inbound message. Legacy drafts lack a generation and fail
closed. Never infer authorization from a queue success or requires_review flag.

Processing checks at claim and finalization, releases database connections during
provider work and preserves the unique source claim. Supersession cannot retract
a request already sent to a provider. No approval endpoint or sender is included.

The eligibility caller must open a database transaction and use the same session
through the decision commit. The helper refreshes and locks the source FOR SHARE,
locks its conversation FOR UPDATE, then refreshes and locks the processing claim
FOR SHARE. Acquire these locks in this order; avoid prelocking a claim before
calling the helper. Process one conversation decision per transaction. The locks
expire on commit or rollback. A previously returned boolean cannot authorize a
later send. The eligibility check also verifies a successful persisted outcome.

A source skipped before analysis records completed processing with error_code
superseded and no provider outcome or draft. If superseded during analysis,
its actual provider decision is historical. Supersession alone creates no handoff.

The supported takeover/release helper holds the conversation lock and increments
the generation on each real transition. Direct SQL updates by the runtime role
can bypass the helper because its existing grants include conversation updates.
Before adding independent ownership writers, enforce generation changes with a
database trigger and restrict direct generation updates.
