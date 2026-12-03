# ADR 0012: Durable production Diagnosis decision plans

- Status: Accepted
- Date: 2026-12-03

## Context

Planning can complete before the graph checkpoint persists. A replacement Worker needs to recover
the accepted plan without resending a provider request or accepting unvalidated arguments.

## Decision

Production uses the registered model invocation and reservation boundary from the Worker. A
planned read is usable only after deterministic compilation against the deployment's actual
diagnosis-only catalog, tenant Incident scope and remaining budgets. The compiler still performs
no I/O to the tool adapters. Tool Gateway authorization remains required at dispatch.

Persist the vetted typed Planning proposal and compiled fingerprint in an append-only PostgreSQL
table keyed by the exact successful model call. Write an independent hash-only plan audit event
in the same transaction. Checkpoint state continues to carry references. A replay at the same
Planning operation verifies the model call, audit and scope, reruns the compiler, and checks the
compiled fingerprint before publishing the same references. The schema stores neither provider
envelopes nor request context. The deployment role can read and insert rows. Updates and deletes
remain with the migration owner.

## Consequences

If a process stops after the model trace completes and before the plan transaction commits, the
operation cannot safely reconstruct the proposal. The model-call reservation prevents a duplicate
provider dispatch. A committed plan can be read back after process replacement. Read-result and
Evidence persistence use their own boundaries. This production decision does not load the
isolated evaluation replay implementation from [ADR 0008](0008-evaluation-effect-replay.md).

The production read adapter reconstructs the authorized plan from the investigating checkpoint
and enforces earlier waves before dispatch. A deterministic claim and completion receipt use the
append-only audit ledger. The completion receipt is valid only when its Evidence row resolves in
the same tenant, Incident, workflow and tool call. A claim without that receipt is uncertain and
blocks further calls. Raw result text never enters this ledger. A separately composed Evidence
sink must enforce redaction, quarantine and immutable Artifact persistence.

## Alternatives

Persisting provider envelopes in checkpoints would widen exposure and bypass the compiled plan
boundary. Retrying an ambiguous model operation would spend a second reservation.

## Verification

Exercise the audited invocation, compilation and replay on PostgreSQL. Reject scope violations,
equivalent queries, altered effects, and uncommitted model results. Verify runtime privileges.
