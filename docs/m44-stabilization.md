# Milestone 4.4 stabilization

Implementation and final validation completed 22 December 2026 on
`feature/ai-conversation-engine`; changes remain uncommitted for independent review.

Scope: P1, P2, P3 and P6 from the retained reliability assessment. Application
business logic, ordering, freshness, expiry and review protections are unchanged.
P4 (failure taxonomy), P5 (quarantine language), P7 (capacity/operations) and P8
(fact stewardship) are deferred. Milestone 4.5 is not started.

## Corrections and contracts

The supersession test inserted a correction without establishing effective order.
PostgreSQL receipt time, acceptance sequence and UUID determine that order;
insertion order alone does not. Its next-turn fixture now sets a later receipt
and increasing acceptance sequence. Original supersession, ineligibility and
no-reprocessing assertions remain intact. Permanent cases cover legacy UUID ties,
sequenced timestamp ties, later messages, delayed provider timestamps and an
event-synchronized newer correction completing while old analysis is paused.
No application ordering expression changed. The historical failure did not record
the two messages' ordering fields, so its exact trigger remains unconfirmed.

Windows errors occurred before four application test bodies. Workspace-local
basetemp alone was insufficient in the sandbox; the approved outside-sandbox
context passed the same selection without permission changes. The runner now
checks create/write/read/list/unlink/rmdir before database provisioning and assigns
a unique run directory. Unsupported contexts fail clearly; no ACL is changed.
The local PostgreSQL connection preflight is bounded to five seconds and stops
before pytest with a clear message if the existing service is unavailable.

Expiry tests previously signalled lock SQL submission. They now additionally
confirm an ungranted advisory lock in `pg_locks`, with the worker blocked by the
test's actual blocker PID according to `pg_blocking_pids`. Bounded polling ends on
that observed condition, not an assumed delay. The existing event, result
assertions, clock-order assertion, 20-second fixture lifetime and expiry-wait
helper are preserved. This is ordinary PostgreSQL lock synchronization, not
authorization or privilege probing.

A test-only observer forwards the unchanged expiry decision and retains its
timestamp, revision ID, expiry, result, lock durations and backend IDs in memory.
It prints only on failure and logs no SQL text, parameters, customer content,
credentials or provider payloads. Hooks/patches are restored on success/failure.
No extra query enters the worker decision path; a separate operator connection
confirms lock waiting. Observer overhead still affects scheduling slightly.

## Supported guarded Windows execution

From `backend`, use the project environment and approved outside-sandbox execution
context where the sandbox denies filesystem operations. Request execution approval
where required. Do not change permissions.

```powershell
$env:AI_PROVIDER='mock'
$env:AI_OPENAI_ENABLED='false'
$env:AI_OPENAI_SYNTHETIC_TRIAL='false'
$env:WHATSAPP_OUTBOUND_ENABLED='false'
$env:AI_SCHEDULING_ENABLED='false'
Remove-Item Env:PYTEST_ADDOPTS -ErrorAction SilentlyContinue
./.venv/Scripts/python.exe tests/run_postgres.py
```

The runner rejects enabled external/scheduling capabilities, retains its local
development configuration check and provisions/migrates only `bristo_phase2_test`.
Normal application data is not written. The printed fresh basetemp is
`backend/test-results/guarded/run-*/pytest`. Do not override/reuse it: pytest can
clear an assigned basetemp. Run directories remain for inspection. Any later
cleanup must verify the resolved target and exclude active/unrelated data.

For focused tests, put explicit node IDs in `PYTEST_ADDOPTS`, then clear it for a
full suite. Fixtures may temporarily set mock-only flags; no live service starts.
Fixtures validate the isolated database, upgrade to head and check schema drift.
Do not repeat full suites without a defined changed condition/diagnostic purpose.
Parallel pytest execution is unverified because environment/settings caches and
migration setup need isolation review first. Future CI needs an isolated database,
its own writable temp workspace, artifact retention and no integration-test skips.

## Validation chronology

Historical failures remain evidence after a passing rerun:

| Execution | Passed | Failed | Errors | Skipped | Warnings | Seconds |
|---|---:|---:|---:|---:|---:|---:|
| Prior implementation full suite | 514 | 0 | 0 | 0 | 1 | 2215.82 |
| Independent acceptance full suite | 513 | 1 | 0 | 0 | 1 | 2155.19 |
| Prior full diagnostic suite | 509 | 1 | 4 | 0 | 1 | 2164.87 |
| Assessment approved focused comparison | 8 | 0 | 0 | 0 | 1 | 20.01 |
| Stabilization focused selection | 37 | 0 | 0 | 0 | 1 | 197.04 |
| Stabilization group after infrastructure recovery | 17 | 0 | 0 | 0 | 1 | 29.76 |
| Stabilization uninterrupted full suite | **531** | **0** | **0** | **0** | **1** | **2511.96** |

The independent failure was
`test_multi_source_expiry_after_all_locks[document-eligibility]`. The later full
diagnostic run passed all four expiry cases but failed
`test_newer_inbound_during_analysis` and had four Windows setup errors. Twelve
measured expiry-case executions across two focused selections and that full run
passed; full-run decisions were 80.936–232.660 ms after expiry. These observations
do not establish the original failure's cause.

Stabilization focused validation passed **37 cases** in **197.04 seconds**, with
zero failures/errors/skips and one existing warning. After the environment resumed,
the existing PostgreSQL container was stopped; one full-suite startup failed
before pytest collection. Its infrastructure log is preserved separately. The
existing container was restarted without replacement or volume reset. A bounded
connection preflight and regression were added, and the stabilization group passed
**17 cases** in **29.76 seconds**, with zero failures/errors/skips and one warning.

Seventeen permanent cases add to the existing 514: five ordering cases, one
concurrent correction, eight preflight cases, two observer lifecycle/output cases
and one unconfirmed-lock rejection case. The single complete execution collected
and passed **531** cases in **41 minutes 51.96 seconds**. A node-ID comparison
against the prior 514-case log found no missing cases; fixture-generated UUIDs
were normalized for comparison. All 48 permanent business-flow cases, the three
synthetic trial completion/error cases, all four strengthened expiry cases and
the four formerly blocked Windows cases passed. No complete test suite was
repeated: the earlier infrastructure attempt did not start pytest.
Overlapping focused/full executions are not additional distinct coverage.

Final Ruff and `git diff --check` passed. Alembic reports the single head
`a31d8e20c647`; an explicit post-suite check on `bristo_phase2_test` reports that
revision and **No new upgrade operations detected**. The full suite passed
populated discovery, integrity and processing-policy round trips (with/without
the role), the variant round trip, legacy-row preservation and active-audit
downgrade refusal. No migration was added or changed. Application and migration
Python hashes match the pre-stabilization snapshot. The existing Starlette/httpx
warning remains; no frontend or real-model quality validation was performed.

Evidence under `backend/test-results/m44-stabilization/`: `focused.log`,
`runner-recovery-focused.log`, `full-suite-infrastructure-preflight.log`,
`full-suite.log`, `schema-check.log` and `coverage-verification.json`.

## Stabilization file inventory

- `backend/tests/run_postgres.py`: importable runner, preflight, unique directories
  and disabled-capability checks.
- `backend/tests/test_ai_postgres.py`: deterministic supersession setup.
- `backend/tests/test_evidence_batch.py`: actual database wait confirmation and
  failure measurement context; original assertions retained.
- `backend/tests/expiry_observation.py`: bounded lock observation and sanitized
  failure-only measurements.
- `backend/tests/test_reliability_stabilization.py`: 17 permanent regression cases.
- `docs/m44-stabilization.md`: contracts, execution guidance, evidence and limits.
- `docs/multilingual-conversation.md`, `docs/roadmap.md`, `README.md`: current status
  links and dated scope/acceptance clarification.

Ignored logs: `backend/test-results/m44-stabilization/`. Experimental assessment
probes were removed previously. These new helpers are permanent test
infrastructure, never application instrumentation.

## Residual risk and acceptance

The historical expiry cause remains **unresolved**, not fixed by stronger tests or
passing reruns. If it recurs, retain failure measurements and use database/test
expertise to distinguish clock behavior, synchronization and application
correctness. Do not loosen expiry, discard the failure or increase arbitrary
waits. Record explicit residual-risk disposition during independent acceptance.

All eight verified business corrections and synthetic trial behavior must remain
passing; the final complete result verifies their existing regressions.
**Recommendation: APPROVE functional Milestone 4.4 acceptance**, with the
historical expiry uncertainty explicitly retained for independent review. No
current blocking regression is known. This recommendation does not establish real-model quality or
production readiness. Native language review, approved real facts, separately
authorized specialist reviews and evaluation budgets remain future prerequisites.
P4/P5/P7/P8 are not implemented by this stabilization.
