# Versioned control-plane API

The control plane exposes versioned business contracts under `/api/v1`. The API process remains separate
from workers and never performs investigation or recovery work inline. It accepts only typed
lifecycle controls and persists their domain records, audit events, and idempotency result in one
PostgreSQL transaction.

## Authentication and authorization boundary

`create_app` accepts a deployment-owned asynchronous principal resolver. The resolver must return
an already validated `Principal` containing Actor ID, Tenant ID, and explicit roles. No HTTP header
is trusted by the core application itself. When no authentication adapter is configured, every
business endpoint fails closed with `401`; `/healthz` remains an effect-free process-liveness
response. `/readyz` performs a bounded runtime-database round trip and returns only `ready` or
content-free `unavailable` (`503`). Neither endpoint grants an authentication bypass or reports
database/credential details.

All resource queries include the authenticated Tenant ID. A resource in another tenant is returned
as `404`, preventing existence disclosure. Read routes require `incident:read` or `audit:read`;
control routes require `investigation:start` or `investigation:cancel`. Admin does not implicitly
receive operator authority.

## Endpoints

| Method and path | Purpose | Required permission |
| --- | --- | --- |
| `GET /api/v1/session` | Return the server-resolved Actor ID, Tenant ID, roles, and derived permissions | authenticated principal |
| `GET /api/v1/incidents` | List tenant incidents in stable newest-first order | `incident:read` |
| `GET /api/v1/incidents/{incident_id}` | Read one tenant incident | `incident:read` |
| `GET /api/v1/incidents/{incident_id}/investigation` | Read the latest bounded Diagnosis progress projection | `incident:read` |
| `GET /api/v1/incidents/{incident_id}/diagnosis` | Read the latest verified ranked Diagnosis report and matching Evidence Gate decisions | `evidence:read` |
| `GET /api/v1/incidents/{incident_id}/recovery` | Read the latest integrity-checked recovery execution, deterministic verification, and resulting route | `incident:read` |
| `GET /api/v1/incidents/{incident_id}/platform-observability` | Read bounded content-free model traces, usage/cost, durable checkpoint projections, and deterministic model-call audit completeness | `audit:read` |
| `GET /api/v1/incidents/{incident_id}/timeline` | Read lifecycle transitions and cancellation requests | `incident:read` |
| `GET /api/v1/incidents/{incident_id}/evidence` | List incident-owned Evidence metadata | `evidence:read` |
| `GET /api/v1/incidents/{incident_id}/evidence/{evidence_id}` | Read one Evidence metadata record | `evidence:read` |
| `GET /api/v1/incidents/{incident_id}/evidence/{evidence_id}/artifact` | Retrieve verified immutable Artifact bytes | `evidence:read` |
| `GET /api/v1/approvals` | List tenant Approval summaries with expiry/invalidation/separation feedback | `approval:decide` |
| `GET /api/v1/approvals/{approval_id}` | Read a hash-verified immutable proposal and Policy review | `approval:decide` |
| `POST /api/v1/approvals/{approval_id}/approve` | Record an idempotent optimistic human approval | `approval:decide` |
| `POST /api/v1/approvals/{approval_id}/reject` | Record an idempotent optimistic human rejection | `approval:decide` |
| `POST /api/v1/incidents/{incident_id}/controls/start-investigation` | Apply `TRIAGED -> INVESTIGATING` and enqueue one durable investigation job | `investigation:start` |
| `POST /api/v1/incidents/{incident_id}/controls/cancel` | Apply immediate or safe-boundary deferred cancellation | `investigation:cancel` |
| `GET /api/v1/audit` | Read the tenant audit sequence | `audit:read` |

Incident and timeline lists use opaque cursors; callers must not construct or interpret them.
Audit pagination uses the contiguous per-tenant sequence as `after_sequence`; the item `sequence`
field remains the PostgreSQL-wide chronology and `tenant_sequence` is the export cursor. Page size
is bounded to 1–100. Each event includes its canonical event fingerprint, and each response has an
`audit-export/v1` manifest binding Tenant ID, input cursor, item range/count, continuation cursor,
and ordered page fingerprint. Reads recompute event fingerprints, compare the private tenant head,
and reject gaps, duplicate identities, tampering, or cursor overshoot with
`AUDIT_INTEGRITY_FAILED`; no partial page is returned. See [Audit ledger integrity, export, and
retention](AUDIT_LEDGER.md) for manifest verification and retention boundaries.

`GET /api/v1/incidents` accepts optional exact `severity`, `state`, and `service` filters that are
combined with the authenticated tenant predicate before cursor pagination. Severity and state use
the versioned domain enums. Service is a 1–128 character normalized identifier limited to letters,
digits, `.`, `_`, `:`, `/`, and `-`; malformed values fail request validation. Every Incident
summary includes its authoritative service scope. A cursor remains opaque and must be replayed with
the same filter set from which it was returned.

`GET /api/v1/incidents/{incident_id}` returns the server-owned service, severity, lifecycle state,
optimistic version, and lifecycle timestamps used by the administration detail route. The paired
timeline response is an ordered, cursor-paged union of state transitions and cancellation
requests. Each item carries consecutive prior/new versions plus actor, reason, occurrence,
correlation, and causation metadata; kind-specific fields describe the prior/new state or the
state/disposition of a cancellation request. The console validates this discriminated response
and replays `next_cursor` unchanged. It does not reconstruct missing events or infer current state
from the timeline.

`POST /api/v1/incidents/{incident_id}/controls/start-investigation` commits the optimistic
lifecycle transition, one exact `workflow.investigate` / `workflow/v1` durable Job, the Job and
Incident audit events, and the idempotency response in the same PostgreSQL transaction. Its
response includes server-derived `job_id` and `workflow_run_id` values. Replaying the same
tenant/actor/key/request returns those exact identifiers without creating another Job; changing
the request under the same key is rejected. A failed transition or failed write rolls the whole
transaction back. The API never executes the workflow inline, and the worker still claims only
type/schema pairs registered by the server.

`GET /api/v1/incidents/{incident_id}/investigation` first proves Incident ownership, then returns
the most recently updated run or an explicit `run: null` when no Diagnosis projection exists. A run
contains graph/projection versions, phase/status, checkpoint sequence, exact used/maximum/remaining
counters for steps, replans, tools, model calls, tokens, and integer-nanounit cost, plus ordered
plan attempts, per-step read-tool progress, bounded replan history, and stable failure codes. It
never exposes tool arguments/results, raw telemetry, prompt content, or checkpoint payloads. The
server revalidates the stored schema, tenant/Incident/run bindings, duplicated relational fields,
and canonical fingerprint on every read; corruption returns the typed
`INVESTIGATION_PROGRESS_INTEGRITY_FAILED` conflict rather than partial data.

`GET /api/v1/incidents/{incident_id}/diagnosis` returns an explicit `result: null` until a verified
report exists. Otherwise it preserves the model's server-validated rank order and exposes each
candidate's supporting Evidence IDs, counter-evidence and treatment, missing evidence,
uncertainty, and model-confidence metadata. Confidence is labeled non-authoritative. A Gate result
is attached only when its persisted canonical claim exactly matches that candidate; it includes
PASS/FAIL, typed reasons, evaluated Evidence IDs, rules/schema versions, evaluation time, and input
and decision fingerprints. Report, trace, tenant, fingerprint, or Gate snapshot corruption returns
`DIAGNOSIS_RESULT_INTEGRITY_FAILED` instead of partial or inferred data.

`GET /api/v1/incidents/{incident_id}/recovery` returns the newest persisted ActionExecution in the
owned Incident scope, or an explicit `execution: null`. An execution includes its exact Approval,
actor, target, expected/current and stable versions, immutable before/after Artifact bindings,
timestamps, terminal failure code, and proposal/Policy/execution fingerprints. A successful
execution may include its sole deterministic health-verification result: the complete stability
window, first and last values for error rate, P95 latency, health endpoint, deployed version, and
new alerts, all five Evidence IDs, PASS/FAIL reasons, and verifier fingerprints. The route is read
only from lifecycle transitions caused by that decision and is reported as pending, closed,
bounded re-diagnosis, human handoff, or deferred cancellation. The API never derives success from
the deployment snapshot alone.

Every response states that `rollback_service` is the recovery action itself and is not eligible for
automatic compensation; failed verification never redeploys the known faulty version. A future
separately authorized reversible write tool would require its own typed record and policy flow and
is not represented by this endpoint. Reads reconstruct domain objects, verify stored fingerprints,
reject multiple verifier results for one execution, and cross-check tenant, Incident, execution,
service, environment, stable version, Evidence bindings, and route shape. Any mismatch returns
`RECOVERY_RESULT_INTEGRITY_FAILED` without partial data.

`GET /api/v1/incidents/{incident_id}/platform-observability` returns at most the newest 100
integrity-checked model-call traces and the newest durable Diagnosis progress projection for at
most 100 workflow runs. Traces contain Prompt/version/hash, provider/model, node/attempt,
correlation/causation IDs, request/response hashes, terminal status and latency, exact token
categories, integer-nanounit cost with source/rate-card provenance, or the typed reason metering is
unavailable. Prompt, context, response, exception, credential, and telemetry bodies are never
returned. Token totals are exact only for the displayed bounded trace set, costs remain separated
by currency, and explicit truncation flags prevent an operator from mistaking a partial window for
an incident lifetime total.

Checkpoint entries are the latest hash-verified durable operator projection for each Diagnosis
workflow run. They expose graph version, phase/status, checkpoint sequence, projection fingerprint,
and observation time; they are deliberately labeled `LATEST_DURABLE_PROJECTION` and do not pretend
to be raw LangGraph checkpoint payloads or a complete checkpoint history. Model-call audit
completeness uses deterministic ruleset `1.0.0`: every displayed call requires one exact,
hash-bound `model.call_started`, and each terminal call additionally requires one exact
`model.call_finished`. Missing or duplicate requirements produce `INCOMPLETE`; trace truncation
produces `PARTIAL`; mismatched tenant, target, correlation, causation, schema, timestamp, or hash
bindings fail closed with `PLATFORM_OBSERVABILITY_INTEGRITY_FAILED`. This scoped UI status is not
the full workflow-path audit result; complete-path assertions use the separate closed catalog and
authoritative record bindings defined by the Phase 11 audit contract.

Evidence lists use the same opaque newest-first cursor convention, ordered by collection time and
Evidence ID. Metadata includes source/query provenance, observation and collection ranges, quality
reasons, lineage, trust and injection classifications, expiry, and the immutable Artifact binding;
it never exposes a storage locator. The `expired` field is evaluated using the server clock.

Artifact retrieval first resolves Evidence through the authenticated tenant and requested Incident.
The configured storage adapter then independently authorizes the read, enforces retention expiry,
and verifies the content hash and size. The API rechecks Artifact ID, tenant, Incident, and hash
against Evidence before returning bytes. Responses are `private, no-store` and expose only safe
identity, hash, schema-version, and redaction headers. Missing and cross-tenant records are `404`,
expired content is `410`, integrity or binding failures are `409`, and an unconfigured Artifact
backend fails closed with `503`.

## Approval review and decisions

Approval lists use an opaque newest-request-first cursor and an optional exact status filter. Each
summary includes risk, authoritative lifecycle version/status, effective expiry, invalidation, and
server-derived separation-of-duties feedback for the authenticated Approver. Detail reads rebuild
the complete typed remediation proposal, Policy input, and Policy decision from an immutable
snapshot and reproduce all Approval fingerprints. If a material revision exists, the response
includes its persisted replacement proposal and a deterministic sorted field diff; incomplete or
tampered content returns `APPROVAL_REVIEW_INTEGRITY_FAILED`.

Approve/reject requests carry the expected Approval version, bounded reason, correlation and
causation IDs, and `Idempotency-Key`. The transaction serializes the durable idempotency claim,
Approval row, lifecycle event, and audit event. It rechecks tenant ownership, `approval:decide`,
invalidation, separation of duties, version, terminal state, and expiry. A late request records
`EXPIRED`; an invalidated Approval returns `APPROVAL_INVALIDATED`; stale or concurrent decisions
return `APPROVAL_STATE_CONFLICT`. The API never invokes recovery from these routes.

## Control idempotency

Every control request requires an `Idempotency-Key` of 1–128 conservative identifier characters.
The durable scope is Tenant ID, Actor ID, operation plus Incident ID, and key. The server hashes the
canonical typed command. Repeating the same command returns the stored response and sets
`Idempotency-Replayed: true`; reusing the key for a different command returns `409`.

The idempotency claim, optimistic Incident update, lifecycle record, and append-only audit event
commit together. A rejected or failed command rolls the claim back, so an incomplete result cannot
mask a later valid retry. PostgreSQL uniqueness plus row locking serializes concurrent uses of the
same key. The audit ledger stores request/result hashes rather than the bodies.

## Error and correlation convention

Every response includes a server-generated `X-Request-ID`. Errors use
`application/problem+json` and a version-stable envelope containing `type`, `title`, HTTP `status`,
machine-readable `code`, bounded `detail`, request-path `instance`, and `request_id`. Request
validation may additionally include field locations, validator codes, and safe reasons; rejected
input values are never echoed.

The stable codes distinguish authentication, permission, resource absence, request/domain
validation, Incident state/version conflict, malformed request, method rejection, and idempotency
conflict. Cross-tenant resources deliberately use `RESOURCE_NOT_FOUND`. Unexpected internal
exceptions are not converted into detailed public errors by this contract.

The generated OpenAPI contract documents the problem media type, `X-Request-ID`, required
`Idempotency-Key`, and the `Idempotency-Replayed` response header. A reviewable snapshot in
`tests/snapshots/openapi_v1.json` records the complete canonical-schema digest plus paths and model
names; any schema drift fails tests and requires an intentional snapshot review.

`GET /api/v1/session` is the console bootstrap contract. It never accepts identity or roles from
the request body or caller-controlled identity headers; it serializes only the Principal produced
by the deployment-owned resolver. Roles and derived permissions are sorted for deterministic
clients. An absent resolver or anonymous result returns the same typed `401` as every business
endpoint.

## Verification

PostgreSQL integration tests exercise migration round trips, anonymous and underprivileged
requests, tenant hiding, combined incident filters, stable pagination, successful controls,
duplicate replay, changed-payload conflict, optimistic/state conflicts, cancellation,
transactional audit/idempotency counts, and tenant-scoped Evidence metadata plus authorized,
hash-bound Artifact retrieval. Recovery read coverage additionally proves empty, successful,
failed-route, cross-tenant, and corrupted-route behavior against real PostgreSQL records.
Platform-observability coverage proves exact and unavailable metering, per-currency totals,
tenant hiding, durable checkpoint projection validation, model-call audit requirements, bounded
reads, and corrupted trace/checkpoint/audit failure paths.
The API contract suite enumerates every `/api/v1` operation and proves an anonymous request receives
the same correlated `401` problem envelope before business storage is used. A separate permission
matrix proves Viewer cannot read or decide Approvals and Approver cannot start or cancel an
investigation. The OpenAPI assertion requires documented `401` and `403` responses, problem media
types, and request-correlation headers for every operation; tenant-hiding tests remain the
authorization proof for shared read permissions.
Framework-level contract tests cover defensive return and cursor branches that the Windows
coverage tracer cannot observe after SQLAlchemy's async greenlet bridge.
