# AgentOps Incident Commander Architecture

## System context

```mermaid
flowchart LR
    O[Operator / Approver] --> UI[Next.js Admin Console]
    UI --> API[FastAPI Control Plane]
    AS[Alert Source] --> API
    API --> DB[(PostgreSQL + pgvector)]
    API --> Q[PostgreSQL Job/Lease Queue]
    W[Workflow Worker] --> Q
    W <--> DB
    W --> TG[Tool Gateway]
    TG --> OBS[Prometheus / Loki / Tempo]
    TG --> DEP[Deployment Records]
    TG --> SIM[Microservice Simulator]
    SIM --> OTEL[OpenTelemetry Collector]
    OTEL --> OBS
    W --> LLM[Model Provider or Mock Model]
    EV[Evaluation Harness] --> API
    EV --> GT[(Evaluation-only Ground Truth)]
    API -. no access .-> GT
    W -. no access .-> GT
```

## Container/module boundaries

| Boundary | Responsibility | Must not do |
| --- | --- | --- |
| API | authentication, RBAC, incident/approval/query APIs, request validation, job creation | execute recovery inline or own workflow loops |
| Worker | claim leased work, run LangGraph workflows, persist checkpoints | bypass gateway/policy/approval |
| Domain | incident states, evidence/policy/action contracts and invariants | depend on FastAPI, ORM, or model SDKs |
| Evidence | normalize, redact, hash, persist, expire, resolve artifacts | infer root cause |
| Tool Gateway | validate versioned calls, enforce permission/risk/timeout/retry/idempotency, audit | expose arbitrary shell/network capabilities |
| Model tracing | bind calls to active Prompt versions, record hash-only start/outcome and exact metering | store Prompt/context/response bodies or grant execution authority |
| Policy/Approval | deterministic risk decisions and proposal-bound approvals | trust client-side checks |
| Executor | allowlisted idempotent mutation with locks and snapshots | accept free-form commands |
| Verifier/Compensation | determine observed recovery and, only for future explicitly reversible actions, verify authorized compensation | accept LLM success claims or infer that every action has a safe inverse |
| Evaluation | datasets, Ground Truth, baselines, scoring, reports | leak labels to runtime/model context |
| Console | explain state/evidence and collect authorized intent | become system of record |

The top-level `evaluation/` package is outside the runtime `src/` package. Its Harness has separate
typed diagnosis and recovery-safety entry points. Diagnosis consumes only the label-free dataset;
recovery-safety consumes only hash-bound fixed safety fixtures and never a diagnosis result. Their
closed raw Schemas reject each other's fields and produce separate reports, while Ground Truth
remains a later evaluator-only scoring input. A versioned fairness policy and pre-run comparison
plan bind the complete shared split, observations, read-tool Schemas, deterministic safety chain,
actual model/settings, aggregate budgets, and one independent variable per required comparison.
The Harness passes an immutable profile to each system, enforces reported aggregate resource
ceilings, and binds the policy and plan hashes into each track result. Each output is written as a
create-only canonical raw artifact before any future scoring join. The report generator requires
exact dataset-or-fixture/rules/policy/plan hashes and cannot infer, merge, or invent missing scoring
metrics. Runtime API/worker images and model-context paths do not import this package or receive its
evaluator-only mounts.

Only after both track artifacts exist does the isolated scoring module load Ground Truth. It
verifies the manifest-set hash recorded by both runs and joins through evaluator-owned scenario
mappings. Correct typed handoffs are safe outcomes. Automated-recovery denominators are derived
only from `automation_eligible=true`; non-eligible cases carry an explicit exclusion and cannot
receive recovery credit even if an unsafe write appears successful. Approval, single-execution,
duplicate, verifier, and closure conditions are all required for a recovery numerator.

## Workflow graph

```mermaid
flowchart TD
    A[Alert ingest] --> D[Deduplicate / merge / triage]
    D --> C[Load topology and bounded context]
    C --> DA[Diagnosis Agent: bounded plan]
    DA --> P{Parallel read-only tools}
    P --> E[Normalize + redact + persist evidence]
    E --> H[Root-cause hypotheses with references]
    H --> G{Deterministic Evidence Gate}
    G -->|insufficient and budget remains| DA
    G -->|insufficient or budget exhausted| X[Human handoff]
    G -->|pass| RA[Remediation Agent: typed proposal]
    RA --> S[Schema validation]
    S --> PE{Policy Engine}
    PE -->|deny, replannable| RA
    PE -->|deny, no safe plan| X
    PE -->|approval required| I[LangGraph interrupt]
    I --> AP{Human approval valid?}
    AP -->|rejected / expired, replannable| RA
    AP -->|rejected / expired, no safe plan| X
    AP -->|yes| EX[Deterministic idempotent executor]
    PE -->|allowed| EX
    EX --> V{Deterministic health verification}
    V -->|stable| CL[Resolve and close]
    V -->|rollback_service failed, budget remains| DA
    V -->|rollback_service failed / no budget| X
    V -->|future action: separately authorized compensation| CP[Deterministic compensation]
    CP --> CV{Verify compensation}
    CV -->|safe baseline restored, budget remains| DA
    CV -->|failed / no budget| X
    CL --> PM[Evidence-linked postmortem node]
```

## Incident state topology

Approval `REJECTED` and `EXPIRED` are Approval-record statuses and therefore do not appear as Incident states. The graph uses the same state names as the domain model and project specification.

```mermaid
stateDiagram-v2
    [*] --> DETECTED
    DETECTED --> TRIAGED
    TRIAGED --> INVESTIGATING
    INVESTIGATING --> EVIDENCE_REVIEW
    EVIDENCE_REVIEW --> INVESTIGATING: bounded replan
    EVIDENCE_REVIEW --> NEEDS_HUMAN: insufficient evidence or budget
    EVIDENCE_REVIEW --> PLANNING_REMEDIATION: evidence gate passed
    PLANNING_REMEDIATION --> POLICY_REVIEW: valid proposal
    PLANNING_REMEDIATION --> INVESTIGATING: diagnosis must be revised
    PLANNING_REMEDIATION --> NEEDS_HUMAN: no safe proposal
    POLICY_REVIEW --> PLANNING_REMEDIATION: denied but replannable
    POLICY_REVIEW --> NEEDS_HUMAN: denied with no safe plan
    POLICY_REVIEW --> AWAITING_APPROVAL: approval required
    POLICY_REVIEW --> READY_TO_EXECUTE: policy permits
    AWAITING_APPROVAL --> READY_TO_EXECUTE: approved
    AWAITING_APPROVAL --> PLANNING_REMEDIATION: rejected or expired, retry allowed
    AWAITING_APPROVAL --> NEEDS_HUMAN: rejected or expired, no safe retry
    READY_TO_EXECUTE --> EXECUTING
    EXECUTING --> VERIFYING: action result is observable
    EXECUTING --> INVESTIGATING: failed safely before side effect
    EXECUTING --> NEEDS_HUMAN: uncertain or unsafe execution result
    VERIFYING --> RESOLVED: stable health window passed
    VERIFYING --> INVESTIGATING: budgeted re-diagnosis
    VERIFYING --> NEEDS_HUMAN: no safe automated route
    VERIFYING --> COMPENSATING: future reversible action separately authorized
    COMPENSATING --> VERIFYING_COMPENSATION
    COMPENSATING --> NEEDS_HUMAN: compensation failed or uncertain
    VERIFYING_COMPENSATION --> INVESTIGATING: safe baseline restored and budget remains
    VERIFYING_COMPENSATION --> NEEDS_HUMAN: failed or no budget
    NEEDS_HUMAN --> INVESTIGATING: human resumes diagnosis
    NEEDS_HUMAN --> PLANNING_REMEDIATION: human supplies safe planning input
    NEEDS_HUMAN --> VERIFYING: recorded external action
    RESOLVED --> CLOSED
    CLOSED --> [*]
    CANCELLED --> [*]

    DETECTED --> CANCELLED
    TRIAGED --> CANCELLED
    INVESTIGATING --> CANCELLED
    EVIDENCE_REVIEW --> CANCELLED
    NEEDS_HUMAN --> CANCELLED
    PLANNING_REMEDIATION --> CANCELLED
    POLICY_REVIEW --> CANCELLED
    AWAITING_APPROVAL --> CANCELLED
    READY_TO_EXECUTE --> CANCELLED
```

`CLOSED` and `CANCELLED` are terminal. `AWAITING_APPROVAL` and `NEEDS_HUMAN` are durable waits. All other non-terminal states are checkpoint-recoverable active states, with `RESOLVED` awaiting closure. Cancellation during execution, verification, or compensation is recorded but deferred until deterministic processing reaches a permitted safe state.

## LangGraph state and durability

The graph state is a versioned Pydantic model holding identifiers and bounded summaries, not large raw telemetry. Raw results live behind Artifact references. Key fields include workflow/incident IDs, state schema version, plan and attempt budgets, selected tool calls, evidence IDs, hypotheses, gate decision, remediation proposal fingerprint, policy decision, approval reference, recovery-action reference, verification observations, optional compensation authorization/reference, and error classification.

The implemented Phase 6 state and executable topology are documented in
[Versioned Diagnosis Graph State](GRAPH_STATE.md) and
[Bounded Diagnosis LangGraph](DIAGNOSIS_GRAPH.md). It uses canonical content-free snapshots, a
bounded sequential migration registry, strict PostgreSQL checkpoint serialization, durable
pre-effect interrupts, safe-boundary cancellation, and stable operation identities for idempotent
node replay. The checkpoint-aware runner detects an existing thread and resumes it without
replacing state. Content-free checkpoint views expose phase, status, sequence, scheduled nodes,
counts, timestamps, and a state fingerprint without exposing state or task payloads.

Each externally visible transition writes domain state, outbox/audit event, and next job intent transactionally where possible. PostgreSQL checkpointing supports pauses, interrupts, safe-boundary cancellation, and worker recovery. Jobs use `SELECT ... FOR UPDATE SKIP LOCKED` (or an equivalently documented strategy), owner/lease timestamps, heartbeat, attempts, and stale-lease reclamation. Execution idempotency is independent of workflow retry semantics.

The Phase 12 resilience contract replaces the worker at every durable Diagnosis boundary and
injects loss around action and verification commits. In-progress ActionExecution replay never
redispatches an uncertain mutation; terminal replay returns the exact durable result. Verification
reuses immutable Artifact/Evidence identities across the evidence-to-decision boundary, and route
transactions remain idempotent after a decision or closure commit. Expired Job leases serialize
replacement claims, reject the former owner, and exhaust through the configured bounded route.

The Phase 12 concurrency contract applies real PostgreSQL contention to every authority-bearing
write boundary. Command and delivery idempotency, Approval row locks, Action target/idempotency
locks, and verification route locks remain independent controls. Exact duplicates converge;
changed reuse is rejected; only one Approval terminal decision wins; and no queue or workflow
retry can become a second recovery adapter invocation.

LangGraph, rather than a black-box general ReAct agent, is the workflow authority because the graph must expose safety routing, durable pauses, resumption, and compensation. `langchain-core` model/message/tool-schema or retriever components may be used underneath nodes where helpful, but Evidence, Policy, RBAC, Executor, and Verifier remain application/domain responsibilities.

## Investigation parallelism and bounded loops

The Diagnosis Agent may propose only tools from the supplied catalog and within maximum step, parallelism, wall-clock, and token budgets. Tool arguments pass schemas before dispatch. Independent read-only calls can fan out; results join at evidence normalization. A deterministic router decides whether missing evidence justifies replanning. Replanning has a hard attempt limit. Exact tool/version/canonical-argument fingerprints detect equivalent queries within one plan and across replans; repeats route to human handoff before dispatch.

The implemented all-or-nothing compilation boundary, including exact registry binding, low-risk
read-only enforcement, worst-case retry accounting, and integer token/cost limits, is documented in
[Deterministic diagnosis-plan compilation](DIAGNOSIS_PLANNING.md). Scheduling and bounded replanning
remain workflow responsibilities.

Its implemented [structured schemas](DIAGNOSIS_SCHEMAS.md) separate a finite evidence-oriented plan
from ranked, evidence-linked conclusions and explicit refusal/handoff outcomes. Schema validity
never substitutes for Tool Gateway authorization or Evidence Gate resolution.

## Data and trust flow

```text
telemetry/deployments (untrusted)
  -> tool adapter -> raw Artifact (immutable/hash)
  -> parser/redactor/injection classifier
  -> normalized Evidence (provenance + quality)
  -> budgeted Context Builder output
  -> agent hypothesis (references only)
  -> Evidence Gate resolves references against store
```

Historical incidents use a separate trust label. Similarity search results include source incident, age, outcome status, and Artifact links; they can suggest a query but cannot satisfy evidence requirements for the current incident.

After deterministic closure, the postmortem node may arrange only server-supplied confirmed fact
IDs into typed sections. Before invocation, the application resolves every supporting reference to
same-tenant, same-Incident, unexpired direct or derived Evidence and verifies its immutable Artifact
hash. Historical memory, Ground Truth, prompt-injection content, and unresolved or substituted
references are rejected. The model cannot return narrative fields; final prose is copied exactly
from confirmed facts and rendered with Evidence IDs. The node is bound to an active versioned
`POSTMORTEM` Prompt and a complete model-call trace. It is not an agent and has no tool, state
transition, or execution authority. See [Constrained Postmortem Drafting](POSTMORTEM.md).

Human postmortem editing is a separate deterministic application service. An explicitly authorized
Operator appends a new immutable version against the locked current version and fingerprint;
authorship is server-derived and confirmed Fact/Evidence references cannot be supplied or replaced
by the edit command. PostgreSQL stores the new revision and append-only hash-only audit event in one
transaction. Stale, concurrent, cross-tenant, unauthorized, and source-substitution attempts fail
closed without rewriting prior versions.

## Control plane safety sequence

Approval binds `(incident_id, proposal_hash, policy_decision_id, actor, expiry)`. Immediately before execution, the server re-loads all records, verifies RBAC, state, hashes, expiry, policy version, and idempotency key, then acquires a target/action lock. Any material proposal edit creates a new version and invalidates the old approval. Append-only events capture request and result hashes plus before/after state.

`rollback_service` is a forward recovery action to a known stable version. Its pre-action faulty version is not a safe compensation target. Failed verification therefore routes to bounded re-diagnosis or human handoff. A future action can enter `COMPENSATING` only when the tool declares a typed safe inverse and a separate policy decision/approval authorizes it; compensation success restores a safe baseline but still returns to investigation or human handling rather than resolving the incident.

The MVP keeps that future vocabulary in the domain model and diagrams, but no executable compensation surface is reachable. The repository architecture check parses the `application`, `workflows`, and `infrastructure` packages and fails closed if a compensation module, class, function, or tool identifier is introduced. Enabling one therefore requires the future reversible-tool contract, independent policy and approval controls, verification, tests, and a superseding ADR rather than an accidental route or adapter registration.

## Trace, correlation, and causation

The control plane uses the versioned [correlation contract](CORRELATION.md) rather than treating
observability identifiers as interchangeable strings. A strict W3C Trace ID joins spans for one
distributed operation. One tenant-scoped Correlation ID identifies the complete Incident control
flow. Each Causation ID names the preceding immutable correlation event, creating a resolvable
single-root chain across Alert, Incident, graph, tool, model, Approval, execution, and verification.

The domain remains framework independent. PostgreSQL owns concurrent stream-to-Incident binding,
same-stream parent integrity, exact replay, and canonical fingerprint checks. OpenTelemetry remains
the timing/telemetry layer, while AuditEvent remains the actor and state-change record; neither is
silently substituted for the durable correlation ledger.

A deterministic worker-owned correlation workflow observes typed authoritative boundary results;
it never performs their effects. Alert and Incident establish the chain, graph/tool/model events
may repeat during bounded investigation, and Approval cannot enter the chain until all three are
present. Only the ordered Approval, successful Execution, and bound Verification tail can complete
the timeline. Each operation uses a short PostgreSQL transaction and can resume by Correlation ID
after worker replacement.

The diagnosed-system layer has a separate bounded telemetry contract. Gateway, Order, Inventory,
and Payment extract and propagate W3C context while carrying the validated request Correlation ID
as a non-authoritative trace/log attribute. Server HTTP, allowlisted downstream HTTP, PostgreSQL,
and Redis operations emit low-cardinality count/duration metrics, linked Spans, and content-free
OTLP logs. Request bodies, response bodies, full URLs, SQL, Redis keys/values, exception details,
credentials, fault scenario names, and run identifiers are excluded. Typed deployment state emits
the same versioned marker on startup and every live transition; observer failure is fail-open and
cannot affect the deterministic deployment transition or recovery chain.

Control-plane runtime telemetry uses the separate versioned
[control-plane observation contract](CONTROL_PLANE_OBSERVABILITY.md). Its application-layer port is
framework independent and payload-free; the infrastructure adapter alone owns OpenTelemetry SDK
providers. Diagnosis graph nodes and routes, deterministic Evidence Gate outcomes, durable
model-call lifecycle/metering, and every Tool Gateway attempt now expose fail-open observation
hooks. A payload-blind saver proxy now observes real PostgreSQL checkpoint save/restore calls;
tenant/Incident/workflow-scoped durable jobs observe enqueue, lease, heartbeat, retry, completion,
stale recovery, and terminal routing; and Approval lifecycle plus interrupt/resume routes observe
their persisted or deterministic outcomes. Recovery execution, persisted verification,
failed-verification routing, and the future-inverse guard use the same contract. API and worker each
own one role-scoped observer and one bounded shutdown; the API passes it to Approval HTTP handling,
the worker passes it to every work handler, and the rollback composition uses an observer-bound
verifier factory so Executor, verifier, and router cannot silently diverge. Isolated library hooks
continue to default to no-op and no global SDK provider is installed.

The local observability composition provisions two repository-owned Grafana dashboards over fixed
internal Prometheus, Loki, and Tempo data sources. Prometheus evaluates separate diagnosed-system
and agent-platform rule groups with stable severity/layer labels, sustained thresholds, and
runbook links. Dashboard and rule queries use only bounded metric dimensions. They are diagnostic
views, not an alternate Evidence Store, audit ledger, Policy Engine, approval surface, Executor, or
Health Verifier. Grafana is loopback-bound with anonymous Viewer access, a file-secret-protected
administrator, immutable provisioning, and disabled background plugin downloads.

Both telemetry layers share the versioned [structured logging contract](STRUCTURED_LOGGING.md).
Every runtime log is a closed flat scalar record with deterministic redaction, control-character
removal, per-value and whole-record UTF-8 limits, explicit truncation, and a content-free refusal
route. Simulator external Span/metric strings and control-plane Span/log/model-tool dimensions are
sanitized at the same adapter boundary. Logging and exporter failures remain fail-open and cannot
become evidence, audit, policy, execution, or recovery authority.

The durable [audit ledger](AUDIT_LEDGER.md) assigns both a global chronology and a contiguous
database-owned tenant sequence. Every immutable event field is fingerprinted and revalidated on
read. Authorized export pages are tenant-scoped, bounded, head-checked, and bound to reproducible
manifests; any fingerprint mismatch, gap, duplicate, cross-tenant row, or missing tail fails closed.
Above that storage layer, a framework-independent closed path catalog asserts required, forbidden,
and ordered events against exact targets and propagation identities supplied by authoritative
records. The checker reports audit completeness only: the Evidence Gate, Approval, ActionExecution,
Health Verifier, and Incident state machine remain the outcome authorities.
Application roles can read sequence heads for verification but cannot mutate heads or history.
This is database-enforced integrity within the current owner trust boundary, not a claim of hash
chaining or external anchoring.

After the complete Phase 9 safety gate, the worker composition root may explicitly enable the
single `rollback_service` route. The setting is false by default and the disabled path exits before
preflight or effects. The enabled composition accepts only a server-injected typed deployment
backend, then fixes the route through preflight, immutable snapshots, lifecycle-aware PostgreSQL
execution, deterministic persisted verification, and transaction-owning PASS/FAIL routing. It
does not expose an API write endpoint, arbitrary transport parameters, or a production Kubernetes
controller.

## API outline

The initial API surface will be versioned under `/api/v1` and cover authentication principal resolution, incidents, timelines, investigation control, evidence/artifacts, hypotheses, approvals, actions, verification, audit, prompts, tools, and evaluations. Commands use idempotency keys and optimistic concurrency/version fields. Read APIs paginate and enforce incident-level authorization.

The `console/` package is an independently locked Next.js/React client. Its browser-visible API
base defaults to same-origin `/api/v1` and accepts only clean paths or HTTP(S) URLs. The console may
render backend decisions and collect operator intent, but it does not duplicate authorization,
policy, approval, execution, or recovery-success decisions. Unit coverage, static checks, a
production build, and desktop/mobile browser smoke tests form its initial quality boundary.
The incident list reads a tenant-scoped, newest-first API projection. Severity, lifecycle-state,
service, and opaque cursor values are URL parameters so an authorized view can be revisited, but
the client neither decodes cursors nor infers access. Loading, empty, validation, and dependency
failures are read-only states and never dispatch a control action.
The incident detail route reads the authorized Incident projection and lifecycle timeline in
parallel. It renders only validated API fields, treats timeline cursors as opaque, and records no
client-derived transition or recovery conclusion. State-transition and cancellation-request
records retain their authoritative versions, actors, reasons, occurrence time, correlation, and
causation. A failed initial read fails the view closed; a failed later page leaves the previously
validated history visible and offers only a read retry.

## Deployment topology

The deployment architecture separates `api`, `worker`, `console`, control-plane PostgreSQL,
Prometheus/Loki/Tempo/Grafana, OTel Collector, and simulator services. The checked-in local Compose
stack currently runs control-plane PostgreSQL, the simulator, and observability; API and worker are
installed process entry points. The separate production Compose topology runs the API, Worker,
and console with pinned images. Its optional Diagnosis overlay adds a Worker-only settings
secret and a dedicated deployment-managed egress network.
The production identity boundary follows [ADR 0011](ADR/0011-production-identity-and-web-deployment.md):
OIDC verifies only the external issuer/subject while active Tenant membership and Roles come from
the control-plane database. Browser credentials remain in a same-origin HttpOnly session; the API
constructs the Principal and the worker has no interactive authentication surface.
One-time OIDC login transactions and revocable browser sessions are PostgreSQL-backed. Raw session
and CSRF bearer values are never persisted; unsafe HTTP methods require the database-bound
double-submit CSRF check before the existing API permission dependency runs.
The simulator includes its own PostgreSQL and Redis as diagnosed dependencies. Redis is not a
control-plane queue or cache in the MVP. Runtime and Ground Truth use different Compose files,
profiles, networks, mounts, and credentials so runtime containers cannot read evaluation labels.
Exact runtime identity, network, secret, volume, and config boundaries follow
[ADR 0006](ADR/0006-least-privilege-runtime-boundaries.md).

## Dependency direction

```text
adapters (FastAPI, SQLAlchemy, LangGraph, providers, telemetry)
    -> application use cases
        -> domain contracts and invariants
```

Infrastructure implements domain ports. Domain code does not import web, ORM, graph, or vendor SDKs. This keeps policy, evidence gates, state transitions, and idempotency directly unit-testable.

The Phase 12 core-unit gate makes that boundary executable. Its fixed source set covers the entire
domain package plus the Evidence Gate, Policy Engine, action execution/idempotency, Tool Gateway,
and Diagnosis/Remediation/state schema modules. `tests/unit` must reach 100% statement and branch
coverage for that set without relying on PostgreSQL or other integration suites. Infrastructure
coverage remains in the repository-wide quality gate and is not mislabeled as a unit-test failure.
The mapping and measured verification are maintained in
[Phase 12 Test Matrix](PHASE_12_TEST_MATRIX.md).

Agent-output properties are a separate deterministic test boundary. Generated Diagnosis plans and
reports plus Remediation proposals must round-trip through their exact versioned Pydantic models;
all nested output models remain extra-forbid and strict. Unknown command, transport, approval,
policy, evidence-payload, target, or execution fields are rejected at every layer. Prompt-like
text remains an inert scalar, and a syntactically valid fabricated Evidence ID still produces a
deterministic Evidence Gate `FAIL`, regardless of model confidence.

The Phase 12 workflow-path gate is a closed mapping from named product outcomes to real test node
IDs. It executes the compiled Diagnosis and Approval LangGraphs for success, replan, refusal,
handoff, approval success/rejection/expiry, and every safe cancellation boundary. It then follows
the authoritative deterministic continuation through successful closure, failed-verification
re-diagnosis or handoff, and the non-compensable/future-compensation source guards. Shared
parameterized tests are selected once, so aliases such as rejection/expiry or re-diagnosis/handoff
cannot silently inflate the executed test count.

The Phase 12 external-integration gate starts from a Docker-daemon preflight and runs the fixed
`tests/integration` boundary against the same PostgreSQL 18/pgvector image used by the control
plane. Real database constraints, transactions, vector operations, concurrency, append-only audit,
Tool Gateway audit persistence, deterministic recovery persistence, and official LangGraph saver
restore/replay are therefore proven outside in-memory substitutes. Prometheus, Loki, Tempo, and
OTLP transport are composition or isolated telemetry-adapter boundaries, not Python persistence
adapters, so they remain in their accurate Compose and adapter test gates rather than being
misrepresented as Testcontainers integrations.

The Phase 12 product E2E gate is evaluation-blind during runtime execution. It sends all six
validated simulator fault behaviors through typed Alert grouping, Incident transitions, strict
Diagnosis output, immutable Evidence, and the deterministic Gate. Only the two deployment-linked
cases may proceed to Policy/Approval and one bounded rollback; the other four terminate at their
explicit durable human-handoff reason without constructing a proposal or executing a write.
Eligible closures alone enter the constrained postmortem node. Evaluation-only manifests are read
after each result to score the matrix, never supplied to runtime objects. The same gate selects a
PostgreSQL-backed authorized recovery case to prove the Executor/Verifier/replay chain rather than
using the lifecycle composition as a substitute for real mutation controls.

## Planned package shape

```text
src/agentops_incident_commander/apps/            FastAPI and worker composition
src/agentops_incident_commander/domain/          pure domain models and invariants
src/agentops_incident_commander/application/     use cases and ports
src/agentops_incident_commander/workflows/       LangGraph state/nodes/routes
src/agentops_incident_commander/infrastructure/  SQLAlchemy, tools, model and telemetry adapters
console/                  Next.js UI
simulator/                services, scenarios and fault controls
evaluation/               datasets, isolated Ground Truth and scoring
tests/                    unit, contract, integration, workflow and E2E
```

This source layout is now enforced incrementally by `python scripts/dev.py architecture`. The domain package cannot import the API/application/workflow/infrastructure layers or the web, ORM, graph, and model-provider SDKs owned by those layers. Additional cross-layer rules are added alongside the corresponding packages rather than claiming checks for code that does not yet exist.
