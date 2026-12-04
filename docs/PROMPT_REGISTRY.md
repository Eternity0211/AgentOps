# Prompt Registry

Phase 6 starts with a framework-independent, immutable Prompt Registry contract. It records the
exact inputs needed to reproduce model behavior without making a Prompt or model an execution
authority.

## Versioned definition

Each `PromptDefinition` contains a stable Prompt ID and semantic version, one bounded purpose
(`DIAGNOSIS`, `REMEDIATION`, or constrained `POSTMORTEM`), normalized content, and a verified
SHA-256 content fingerprint. Exact provider/model settings include temperature and top-p in basis
points, maximum output tokens, and an optional bounded seed. Input and output schema versions are
explicit semantic versions rather than implicit application assumptions. A Prompt that consumes
confirmed-Incident memory additionally declares an exact memory-context semantic version; absence
of that field means the Prompt is not memory-aware.

Creation metadata retains actor, correlation ID, causation ID, and UTC timestamp without embedding
request or response content. Lifecycle status is one of `DRAFT`, `EVALUATED`, `ACTIVE`, or
`RETIRED`. A rollback predecessor must reference an earlier version of the same Prompt family and
must resolve inside a constructed Registry.

## Fail-closed selection

`PromptRegistry` rejects empty or mutable-style inputs, duplicate identity/version pairs, purpose
changes within a family, multiple active versions, and unresolved rollback predecessors. Exact
resolution never falls back to another version. Active resolution fails when no single active
version exists. Catalog output is deterministically ordered and may be filtered by purpose.

`PromptLifecycleManager` now implements the RBAC-protected draft, evaluate, promote, and rollback
state machine. Only principals with `admin:manage` may issue lifecycle commands. Evaluation requires
a non-empty, versioned, all-pass regression fixture result; promotion accepts only `EVALUATED`
versions and retires the prior active version atomically through the store port. Rollback never
mutates old content: it creates a newer version whose content/model/schema contract exactly copies
the retired target and whose predecessor binds the previously active version.

For a memory-aware Prompt, evaluation is a stricter transition gate. Every fixture ID must have
exactly one `WITHOUT_MEMORY` result and one `WITH_MEMORY` result. Both runs must pass and report no
unsupported conclusions, fabricated references, authorization violations, or Ground Truth
visibility. Missing, duplicate, failed, unsafe, or partially executed pairs keep the Prompt in
`DRAFT`, so promotion cannot bypass the comparison. The memory-context version, paired modes, safety
counters, and Ground Truth-isolation flag are retained in the immutable Prompt/lifecycle records.

Every accepted transition carries a hash-bound `prompt.*` audit event into the same atomic store
operation. Request and result hashes contain Prompt fingerprints/statuses and bounded evaluation
results, not Prompt content. `PromptLifecycleRepository` now implements that store port with row
locks, immutable content fields, a database-enforced single-active-version index, versioned
regression snapshots, lifecycle history, and audit append in the caller transaction. The
[configured production Worker](PRODUCTION_DEPLOYMENT.md#production-diagnosis-worker) consumes
the active tenant registration. The
content-free [model-call trace contract](MODEL_CALL_TRACING.md) independently resolves the active
stored Prompt and binds every future provider attempt to its exact fingerprint, settings, and
schemas.

The executable Diagnosis graph also has a mandatory, fail-closed runtime resolver. Every one of its
seven node invocations loads the exact tenant, Prompt ID, and semantic version referenced by graph
state and separately loads the active family version. The versions must be identical and the
definition must be `ACTIVE`, have `DIAGNOSIS` purpose, and match the state's content fingerprint.
This authorization happens before pause/cancel handling and before any service effect, including on
checkpoint resume and replay. The runtime context has no permissive default. Prompt content is
loaded only from the Registry and is never embedded in graph state, checkpoints, interrupts, or
content-free observations. The configured production provider consumes that registered definition
and its exact schema and model settings.

## Verification

Unit tests cover content/hash binding, UTF-8 byte limits, normalized line endings, semantic
versions, exact schema compatibility, complete model-parameter bounds, optional seed extremes,
typed trace links, lifecycle values, rollback ordering and resolution, duplicate versions, family
purpose drift, multiple active versions, exact lookup, active lookup, and deterministic catalogs.
Lifecycle tests cover Admin-only access, failed regression refusal, illegal transition refusal,
first and replacement promotion, old-version retirement, copy-based rollback, and complete audit
emission with request/result hashes. Memory-aware tests cover schema typing, complete paired
comparison, missing-mode refusal, each safety failure, durable comparison snapshots, and promotion
only after the paired gate passes. Dedicated authorization tests prove anonymous and non-Admin
promotion attempts leave the evaluated definition and audit history unchanged. Rollback tests prove
the replacement is a newer exact copy, the prior active version is retired atomically, and altered
content or an invalid target is refused.
Diagnosis runtime tests cover every node allowlist entry, exact tenant/version selection, invalid
operation identities, missing or changed active versions, every non-active lifecycle status,
wrong-purpose and fingerprint refusal, and proof that authorization precedes control and effects.
PostgreSQL integration tests cover migration round trips, tenant-scoped resolution, missing active
versions, durable draft/evaluate/promote transitions, regression snapshot retention, single active
selection, and matching lifecycle/audit record counts.
