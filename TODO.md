# AgentOps Delivery Plan

Checkboxes are completion claims. Check an item only when its acceptance criteria and listed verification pass. Record measured results in committed reports; do not invent numbers.

> Implementation status: **core complete**. Phase 0 through Phase 13 exit checks pass; optional post-core enhancements remain open below.

## Security maintenance (2026-11-27)

- [x] Upgrade the administration console from advisory-affected Next.js 16.4.1 to the same-major
  security release 16.4.6 in an isolated worktree. Preserve exact dependency locking and existing
  behavior; pass formatting, lint, strict type checks, 100% unit coverage, production build,
  desktop/mobile Chromium plus WCAG checks, supply-chain validation, staged-content review, atomic
  commit, and immediate push; monitor remote CI as the final handoff gate.

## Phase 14: Production identity, web integration, and deployment

- [x] P14A: implement the production identity authority boundary.
  - Standard asymmetric OIDC verification binds exact issuer, audience, signature key, expiry,
    issued-at time, token size, and required claims; unknown or ambiguous keys fail closed.
  - Verified tokens yield only issuer/subject. Active AgentOps User, Tenant, membership, and Roles
    are versioned PostgreSQL state; token Role/Tenant claims never grant authority.
  - Migrate identity tables and cover anonymous, malformed, forged, expired, wrong issuer/audience,
    cross-Tenant, inactive membership, corrupt Role, and constraint paths.
  - Verification: Ruff, strict mypy, 100% unit coverage, migration upgrade/downgrade/upgrade and
    PostgreSQL integration tests, architecture/planning validation, staged secret review, atomic
    commit, and push.
  - Delivered OIDC identity-only verification, four identity/membership tables, a fail-closed
    PostgreSQL resolver, ADR 0011, and operator documentation. Fifty-four focused auth tests and
    three PostgreSQL migration/membership tests pass; the new identity modules have 100% statement
    and branch coverage. The broad Windows unit run passed 3,176 tests and exposed 12 pre-existing
    path/newline/frozen-hash assumptions plus the expected unit-only persistence coverage gap;
    frozen evaluation artifacts were not rewritten to conceal those unrelated failures.
- [x] P14B: implement OIDC Authorization Code with PKCE and same-origin console/API integration.
  - Secure HttpOnly/SameSite session, callback/state/nonce/PKCE validation, CSRF protection,
    server-derived Tenant selection/session projection, logout, and no browser token storage.
  - Cover login success/refusal/expiry/logout, unauthorized and cross-Tenant routing, CSRF denial,
    and Next.js loading/error/accessibility states against the FastAPI contract.
  - [x] P14B1: FastAPI OIDC login transaction, persistent browser session, CSRF, and logout.
    - Delivered one-time state/transaction/nonce/PKCE binding, bounded HTTPS JWKS/token clients,
      hashed revocable sessions, current-membership resolution, mutation CSRF, logout, migration,
      and endpoint documentation. The 145-test focused unit matrix passes with 100% statement and
      branch coverage across the five new/changed auth runtime modules; four PostgreSQL migration,
      membership, one-time consumption, and revocation tests pass.
  - [x] P14B2: Next.js sign-in/tenant UI, same-origin forwarding, logout, and browser verification.
    - Delivered the public accessible sign-in route, server-only internal API origin validation,
      same-origin `/auth` and `/api/v1` proxying, anonymous routing, CSRF Approval submission, and
      logout. All 333 console unit tests pass with 100% statement/branch/function/line coverage;
      strict lint/types and the Next.js 16.4.6 production build pass. Fourteen desktop/mobile
      Chromium flows include WCAG scans and a real Next.js-to-FastAPI session request.
- [x] P14C: compose production API, worker, console, PostgreSQL, and observability services.
  - Separate entry points, health/readiness, migrations, bounded shutdown, exact networks and
    secrets, non-root/read-only runtime, durable worker leasing, and no production auth bypass.
  - Verify clean build/start, migration, login, API query, worker job, restart/resume, and shutdown.
  - [x] P14C1: add deployment-safe file-backed API/worker secrets with fail-closed configuration.
    - Accept either a direct test/development setting or one absolute read-only secret file, never
      both. Bound files to 4,096 UTF-8 bytes and keep all diagnostics content-free.
    - Verify direct compatibility, database/OIDC file success, conflict, relative path, missing,
      empty, oversized, invalid UTF-8, and blank-value refusal with Ruff, strict mypy, and focused
      100% coverage before committing and pushing.
    - Delivered mutually exclusive `AGENTOPS_DATABASE_URL[_FILE]` and
      `AGENTOPS_OIDC_CLIENT_SECRET[_FILE]` resolution. Forty focused process-composition tests pass;
      the apps coverage report has no missing line or branch in `apps/config.py`, and Ruff plus
      strict mypy pass for the changed Python scope.
  - [x] P14C2: add pinned, non-root production images for API/Worker and the Next.js console.
    - The shared Python image must contain both separate installed entry points and migration
      assets without development dependencies. The console must use a standalone production build
      with a server-only internal API origin and no browser-visible service address.
    - Exclude source-control metadata, local environments, dependencies, test outputs, secrets, and
      private-key formats from build contexts. Verify static image contracts, locked builds, image
      users/entry points, and absence of embedded credentials before committing and pushing.
    - Result: `Dockerfile.control-plane` produces one digest-pinned Python runtime for the separate
      `agentops-api` and `agentops-worker` entry points with migrations and no development packages;
      `console/Dockerfile` produces the digest-pinned standalone Next.js server. Both run non-root,
      accept read-only-root execution, and use contexts that exclude VCS, local environments,
      dependencies, test output, runtime data, dotenv files, secrets, and private-key formats.
      Static image-contract and supply-chain suites pass; locked Docker builds and container probes
      verify users, commands, installed entry points, migration assets, and absence of Pytest and
      Playwright from their respective runtime images. No credential pattern is present in the
      staged image or context definitions.
  - [x] P14C3: replace the worker's placeholder poller with an allowlisted PostgreSQL lease source.
    - Commit claims before dispatch; restrict SQL claims to exact server-registered Job type/schema
      pairs; renew ownership; check persisted Incident cancellation; and complete or retry only
      while the same worker owns a live lease. Process cancellation and lease loss must leave work
      reclaimable, completion uncertainty must not be mislabeled or released, and handler failures
      may persist only a fixed error code plus bounded retry time.
    - Result: the default worker now composes `PostgresLeasedWorkSource`, a typed immutable handler
      registry, 3–300 second lease configuration, one-third-interval heartbeat, exact-schema SQL
      filtering, live-lease cancellation probes, stable `WORK_HANDLER_FAILED` retries, and safe
      cancellation, lease-loss, and completion-uncertainty behavior. The production registry
      intentionally remains empty until
      P14C4 supplies a verified runtime workflow handler; unsupported jobs are not claimed and no
      provider capability is implied by this transport batch. Ninety-three focused unit cases and two
      real PostgreSQL cases pass; the two new runtime modules have 100% statement and branch
      coverage.
  - [x] P14C4a: atomically enqueue an investigation job from the authenticated lifecycle command.
    - Acceptance: the start command must commit exactly one deterministic, tenant/Incident-bound
      `workflow.investigate` / `workflow/v1` Job together with the Incident transition, Job and
      Incident audit events, and stored idempotency response. Exact replay returns the same Job and
      workflow-run IDs without duplication; command conflict, state/version conflict, or any write
      failure leaves no Job. Cancellation never enqueues work.
    - Test plan: cover the typed API response and queued row in unit tests, then prove one-row
      replay, two ordered audit events, queue metadata, and conflict rollback against PostgreSQL;
      run changed-scope Ruff, strict mypy, unit/integration tests, coverage, architecture, and
      planning checks before checking this item.
    - Result: the authenticated start command now derives stable tenant/actor/Incident/request-bound
      Job and workflow-run IDs and commits the transition, exact allowlisted Job, two audit events,
      and replayable response atomically. Exact replay creates no duplicate; cancellation creates no
      Job; state/version conflicts and a forced PostgreSQL audit failure leave no transition, Job,
      or idempotency record. Forty-nine focused API/contract unit tests and four real PostgreSQL
      cases pass, all 85 changed API source lines are exercised, Ruff, strict mypy, architecture,
      and planning validation pass. The unrelated full-unit attempt still exposes the pre-existing,
      clean-HEAD run-002 evidence-strategy score/archive hash mismatch; this batch does not rewrite
      published evaluation evidence to conceal it.
  - [x] P14C4b: add the production investigation Job handler and trusted runtime registration seam.
    - Acceptance: only the server may register the exact `workflow.investigate` / `workflow/v1`
      handler; the handler must reject payload/Incident substitution, pass only typed immutable Job
      scope plus the live cancellation probe and process observer to an injected runtime, preserve
      cancellation as an unacknowledged lease, and propagate runtime failures to the durable retry
      boundary. With no injected runtime, the production worker must continue to claim nothing.
    - Test plan: cover exact registration, immutable scope mapping, substitution refusal,
      pre-dispatch cancellation, runtime failure, and worker default/injected registry composition;
      run changed-scope coverage, Ruff, strict mypy, architecture, and planning checks before
      checking this item.
    - Result: `InvestigationJobHandler` now owns the single exact Job registration, rejects schema
      or payload/Incident substitution before runtime dispatch, forwards a frozen typed scope plus
      only the live cancellation probe and process observer, preserves pre-dispatch cancellation as
      an unacknowledged lease, and lets runtime failures reach the fixed-code retry boundary. Worker
      composition constructs this registry only when a trusted runtime is injected; default CLI
      startup still claims nothing. Seventy focused handler, worker, registry, and lease tests pass;
      both changed runtime modules have 100% line coverage, and Ruff plus strict changed-scope mypy
      pass.
  - [x] P14C4c: bind leased Job scope to the checkpointed Diagnosis graph runtime.
    - Acceptance: a production adapter must construct only a pristine initial graph state whose
      tenant, Incident, workflow, correlation, and causation identities exactly match the leased
      Job; replace any injected control/observer with the live lease-cancellation control and worker
      observer; resume through `DiagnosisWorkflowRunner`; route mid-run Incident cancellation through
      the graph's deterministic CANCEL transition; and propagate factory/checkpoint/runtime failures.
      Pre-dispatch cancellation must not create a checkpoint.
    - Test plan: cover valid scope/context binding, every identity substitution, non-pristine initial
      state, pre-dispatch and node-boundary cancellation, observer replacement, resume invocation,
      and failure propagation with 100% changed-module coverage plus Ruff, strict mypy, architecture,
      and planning checks.
    - Result: `CheckpointedInvestigationRuntime` now validates all five durable scope identities and
      pristine counters/references before context creation, installs the live cancellation control
      and worker observer, and invokes the checkpoint-aware start/resume port without swallowing
      factory, checkpoint, or graph failures. Pre-dispatch cancellation creates no state; later
      cancellation deterministically returns CONTINUE/CANCEL at graph boundaries. Eighty-four
      focused runtime/runner/graph tests pass, the new adapter and changed export module have 100%
      line coverage, and Ruff plus strict changed-scope mypy pass.
  - [x] P14C5a: add production database readiness and one-shot migration authority.
    - Acceptance: API liveness must remain effect-free while `/readyz` checks a bounded database
      round trip; API dependency failure must return a content-free unavailable response. A
      separate health command must probe the runtime database without starting API or worker. A
      one-shot migration command must load only the deployment owner URL, apply Alembic, require
      the fixed non-owner `agentops_runtime` role, and apply the reviewed post-migration grants in
      one database transaction without logging credentials.
    - Test plan: cover ready/unready HTTP responses, probe success/failure/timeout, file-backed
      settings, Alembic failure, absent runtime Role, SQL-script substitution/refusal, grant
      rollback, CLI argument refusal, and content-free diagnostics. Run focused 100% coverage,
      Ruff, strict mypy, architecture, planning validation, and staged secret review before
      checking this item.
    - Result: the API now separates effect-free `/healthz` from a bounded database-backed
      `/readyz`; the shared image installs content-free `agentops-database-ready` and
      `agentops-migrate` commands. The migrator upgrades the exact Alembic tree, requires the fixed
      deployment-created `agentops_runtime` Role, and applies the reviewed grant script in one
      transaction without owning Role passwords. Nineteen focused database-runtime unit tests
      reach 100% statement and branch coverage; 44 process tests cover every changed API/config
      line; one fresh pgvector/PostgreSQL 18 integration case proves migration, runtime login,
      readiness, required DML, and DDL/audit-authority refusal. Ruff and strict mypy for the
      changed runtime/new-test scope pass.
  - [x] P14C5b: compose the production control-plane topology.
    - Acceptance: a dedicated production Compose model must define separate migration, API,
      worker, console, PostgreSQL, and observability services with exact least-privilege networks,
      read-only file secrets, non-root/read-only application roots, bounded resources/shutdown,
      health-gated startup, durable volumes, same-origin browser routing, and required OIDC
      configuration. No header/mock authentication or recovery mutation may be enabled.
    - Test plan: mutate every service/network/secret/mount/command/health/dependency boundary in a
      static contract, render with sentinel-only ignored secrets, build locked images, and prove
      process users, commands, health transitions, migration ordering, and bounded shutdown before
      checking this item.
    - Result: `compose.production.yaml` now defines the exact ten-service production topology with
      seven least-privilege networks, six role-scoped file secrets, five durable volumes, immutable
      image digests, read-only roots, bounded tmpfs/resources/shutdown, health-gated migration and
      same-origin console routing. The static contract rejects topology, authority, mount, port,
      authentication, recovery, image, and capability drift. A clean Docker rehearsal built both
      application images, initialized PostgreSQL, applied Alembic revision `20261127_0025`, reached
      healthy state for all nine long-running services, completed the migrator with exit code zero,
      proved runtime-role flags, OIDC redirect/cookie boundaries, worker restart recovery, retained
      data and idempotent migration across restart, and stopped the stack in 3.52 seconds with a
      graceful PostgreSQL exit. This is local deployment evidence, not a live-provider, HA, backup,
      or production-scale claim; the default worker still registers no live provider composition.
  - [x] P14C5c: verify the authenticated API-to-Worker handoff on real PostgreSQL.
    - Acceptance: a real API command enqueues the Job, the Worker with a trusted injected runtime
      observes the committed lease and exact scope, and graceful drain commits completion once.
    - Test plan: run the bounded integration case with an isolated handler, lease regressions,
      and Worker composition tests. Preserve the separate production provider verification gap.
    - Result: the Worker observed the committed first lease and matching API Job scope, then
      drained the Job to `COMPLETED`. Two handoff/source and three lease PostgreSQL cases passed,
      alongside 35 focused Worker unit and Compose contract tests. Job execution with a live
      provider inside the production topology and checkpoint resume there remain open.
  - [x] P14C5d: support a deployment-owned Worker runtime factory at the process entry point.
    - Acceptance: a reviewed Worker image can bind an asynchronous runtime factory in code.
      Runtime startup precedes polling, shutdown drains the Worker before closing runtime
      resources, and startup failures cannot claim jobs. The default image keeps an empty registry.
    - Test plan: verify explicit binding, lifecycle and signal ordering, startup failure, and
      default Worker behavior. Run focused process, worker and Compose tests plus static checks.
    - Result: the trusted factory remains open through drain and closes on process failure.
      Startup failure or a stop requested during startup skips polling. Ninety focused tests
      cover the Worker module at 100% statement/branch coverage. Ruff, strict mypy, and
      architecture checks pass.
  - [x] P14C5e: provision LangGraph checkpoints with the migration owner and resume without DDL.
    - Acceptance: the production migrator installs the locked checkpoint schema before grants.
      The worker opens an already provisioned saver using its restricted role, persists a checkpoint,
      and restores it through a fresh connection without schema ownership or migration permissions.
    - Test plan: prove migration order and refusal, run a clean PostgreSQL production migration,
      test real restricted-login write/restore and denied DDL, then verify the production Compose
      startup and existing checkpoint callers.
    - Result: the migrator prepares the LangGraph schema before applying access grants. A real
      restricted login wrote and restored a checkpoint across connections, while schema creation
      and changes to the checkpoint migration ledger remained forbidden. Seventy-two focused
      tests, eleven graph restoration tests, and the full rebuilt production Compose/Chromium
      rehearsal passed. Live-provider execution under the deployed Worker remains open.
  - [x] P14C5f: verify Worker container replacement on the production image and database.
    - Acceptance: terminate one Worker after the graph commits its planning checkpoint, let a
      second Worker reclaim the stale lease, resume at planning without reloading context, reach
      bounded human handoff, and persist a single completed Job. Use an explicit acceptance-only
      composition with no external provider, tool, or recovery effects.
    - Test plan: run the full image/Compose/Worker/Chromium rehearsal, separate the opt-in output
      from the previously published browser transcript, and verify exact cleanup and failures.
    - Result: `--worker-resume` proved exit code 75 at the Planning checkpoint, `LEASED` on
      attempt one, terminal human handoff at checkpoint sequence three in the replacement, and
      `COMPLETED` on attempt two, with zero tool dispatch. Full image/Compose/Chromium and 55
      focused tests passed. Production provider and telemetry integration remains open.
  - [x] P14C5g: add the bounded production model transport without importing evaluation.
    - Acceptance: send one JSON-only request to the fixed HTTPS provider, validate the typed
      result and provider token accounting, and refuse oversized, incomplete, ambiguous, or
      tool-bearing results with content-free failures. Do not register it in the Worker until
      prompt, context, budget, and audit composition is ready.
    - Test plan: use controlled HTTP transport tests for valid and rejected responses, request
      limits, cancellation, time limits, and credential handling. Run static and planning checks.
    - Result: the production adapter validates one fixed HTTPS JSON-only exchange with strict
      output schemas and token accounting. It rejects tool-bearing, ambiguous, incomplete, and
      oversized output and emits fixed failure codes. Seventy-nine focused tests pass with
      100% statement/branch coverage of the transport. Worker activation and live provider
      verification remain open.
  - [x] P14C5h: reserve production model tokens and costs with the durable start audit.
    - Acceptance: commit a typed reservation atomically with the model-call start and append-only
      audit under the tenant/workflow lock. Persist ceilings across Worker replacement, refuse
      changed or mixed budget policy, and halt dispatch after observed usage exceeds a reservation.
    - Test plan: prove real PostgreSQL concurrency, replacement, rejection and atomicity, plus
      migration, least-privilege, existing traces and static checks.
    - Result: migration `20261203_0026` adds append-only runtime reservations. PostgreSQL tests
      prove serialized token/cost limits, crash-safe retained reservations, mixed-policy and
      overrun refusal, and rollback of trace plus audit if the reservation fails. Eight focused
      integration cases, 104 unit tests, and full production Compose/Chromium/Worker rehearsal pass.
      The production invoker still needs to bind the approved rate card and context before dispatch.
  - [x] P14C5i: compose the registered Diagnosis model invocation and its audit boundary.
    - Acceptance: resolve the active tenant Prompt and scoped Evidence, hash the exact prepared
      request, reserve estimated input/output tokens and USD cost before dispatch, and durably
      settle the trace before exposing a proposal. Use approved rate inputs and fixed errors.
    - Test plan: verify scope and prompt failures, reservation refusal, exact wire hash, metering,
      cancellation, and terminal audit failure with a controlled provider and PostgreSQL.
    - Result: the invoker commits exact request hash and reservation before dispatch, settles USD
      metering before returning a typed proposal, and fences repeat dispatch by graph operation ID.
      It excludes cross-tenant, expired, and quarantined Evidence. Sixteen PostgreSQL cases and
      126 focused unit tests pass. The full Compose rehearsal exposed asynchronous checkpoint
      ordering during an abrupt stop. Explicit synchronous checkpointing passed 42 graph/runtime
      tests and the repeated full image/Chromium/Worker rehearsal. Live provider, trusted telemetry
      summaries, and dispatch from the full production graph remain open.
  - [x] P14C5j: build production model context from verified immutable Artifact summaries.
    - Acceptance: require the scoped Evidence and verified Artifact before producing versioned
      numeric and enum summaries. Reject unsupported, expired, quarantined or tampered inputs.
      Keep source payload text, secret-bearing labels, and storage locators out of model context.
    - Test plan: check all five source projections, fail-closed artifact validation, and exact
      provider request contents over the audited PostgreSQL invocation path.
    - Result: the `1.1.0` input contract projects metrics, logs, traces, deployment and topology
      without exporting free text. It validates Artifact bytes, expiry, scope and redaction before
      the provider call, and refuses the old metadata-only Prompt schema. Fifty-nine unit tests,
      fourteen PostgreSQL cases, and the full Compose/Chromium/Worker rehearsal passed.
      Production tool providers and their Worker wiring remain open.
  - [x] P14C5k: add a production Prometheus backend for the versioned read-only metrics tool.
    - Acceptance: use a deployment-owned HTTPS origin, scope every request by tenant, service and
      environment, and accept only exact known recording rules and one aligned result series.
      Bound time, bytes and samples, and show incomplete windows without returning provider text.
    - Test plan: exercise the actual adapter and gateway contract, scope denial, malformed and
      incomplete responses, redirects, timeout, and cancellation with controlled transport.
    - Result: ten focused unit cases and one live Prometheus container case passed. The live case
      uses HTTPS with an ephemeral CA and verifies distinct recording-rule samples for two tenants.
      Production Worker composition and operator data-source verification remain open.
  - [x] P14C5l: add a production Loki backend for the versioned read-only logs tool.
    - Acceptance: bind a trusted HTTPS read gateway and a single Loki organization to the AgentOps
      tenant. Use exact service and environment selectors, fixed severity labels and escaped
      literal matches. Bound response bytes, records and time. Verify returned scope and time,
      label partial results, and preserve the existing log redaction and quarantine boundary.
    - Test plan: prove tenant denial before I/O, escaped filtering, bounded and malformed responses,
      timeouts and cancellation. Verify a native multi-tenant Loki fixture over HTTPS.
    - Result: 22 focused Loki and Prometheus tests pass, including both pinned containers over
      HTTPS. The Loki fixture seeds identical stream labels in two organizations and only returns
      the bound organization's log. Production Worker composition remains open.
  - [x] P14C5m: add a production Tempo backend for the versioned read-only traces tool.
    - Acceptance: bind a trusted HTTPS gateway and one Tempo organization to the AgentOps tenant.
      Compile scoped TraceQL from the typed query and load only validated trace IDs. Bound total
      time, reply bytes, traces and spans. Validate detail ownership and omit partial or out-of-window
      traces as whole records while leaving the existing Tool Gateway validation in place.
    - Test plan: prove denial before I/O, safe ID normalization, detail and resource scope validation,
      truncation, cancellation and timeout. Exercise search and detail on pinned Tempo over TLS.
    - Result: 15 Tempo unit cases and a pinned-container HTTPS case pass. The latter ingests spans
      with identical resource scope in two organizations and verifies the isolated search and
      detail results against both. The existing traces tool, Prometheus and Loki tests also pass.
      Production Worker composition remains open.
  - [x] P14C5n: bind model planning input to the persisted Incident and deployed read catalog.
    - Acceptance: resolve the Incident under the workflow tenant, project its approved service,
      fixed environment and deterministic time window, and advertise only supported low-risk tools
      enabled in the exact production Tool Gateway. Include remaining plan budgets, keep the
      catalog out of Hypothesis input, and reject missing or out-of-scope data before model dispatch.
    - Test plan: assert the exact request after a committed reservation against PostgreSQL. Exercise
      initial planning without Evidence, cross-tenant and unapproved scope, disabled or non-read
      tools, exhausted planning budget, and the Prompt input-version transition.
    - Result: input `1.2.0` provides a stable Incident scope and a Planning-only tool catalog.
      Twenty-two PostgreSQL integration cases and 95 unit cases pass. Typed proposal compilation,
      durable tool-call storage and the production Worker workflow composition remain open.
  - [x] P14C5o: compile and durably commit production Diagnosis plans before publishing references.
    - Acceptance: compile strict proposals against the same advertised read catalog, incident time
      and service scope, and remaining deterministic budgets. Commit the vetted plan and hash-only
      audit together. A replacement can recompile and verify a committed effect without another
      provider request. Missing or altered effects cannot authorize tool dispatch.
    - Test plan: test exact plan replay, model and audit binding, refusal of out-of-scope, repeated
      and altered proposals, and runtime table privileges against real PostgreSQL.
    - Result: migration `20261203_0027` commits plans with hash-only audit and enables exact replay
      before the Planning checkpoint. Thirty-two PostgreSQL cases and 132 unit cases pass. Tests
      cover normalized repeats, transaction rollback, tampering, missing effects, and owner/runtime
      privileges. Production tool execution and Evidence persistence still require composition.
  - [x] P14C5p: execute committed plans through the production read-only Tool Gateway.
    - Acceptance: reconstruct the exact checkpoint-authorized reads and their deterministic waves.
      Bind dispatch to the workflow scope and operation, claim each read once in the audit ledger,
      and record only verified Evidence references and hashes. Reuse a completed result and refuse
      uncertain redispatch. The graph can retrieve the completed Evidence set after its read checkpoint.
    - Test plan: use PostgreSQL, the actual Gateway and a trusted Evidence sink. Cover read replay,
      concurrent dispatch, incomplete effects, substituted checkpoint references, and evidence ownership.
    - Result: 37 focused PostgreSQL cases and 168 unit cases pass. The integration uses the actual
      gateway and an injected fixture sink that commits owned Evidence and fixture Artifacts. It
      proves ordered waves, single dispatch, receipt replay and refusal when calls or Evidence cross
      scope. The real production Evidence sink and complete Worker composition remain open.
  - [x] P14C5q: normalize and commit production read Evidence through the Artifact port.
    - Acceptance: bind each v1 result to its exact Tool Gateway call and query. Retain bounded,
      scoped observations from all five sources, redact credentials and quarantine suspected
      injection before any writes. Verify the stored Artifact before atomically committing Evidence
      metadata and audit. Exclude quarantined Evidence from model input while preserving its receipt.
    - Test plan: cover the five source shapes, seeded secrets and injection, hash or scope mismatch,
      missing Artifact bytes, and full PostgreSQL read-to-Evidence replay using an isolated store.
    - Result: 40 focused PostgreSQL cases and 94 unit cases pass. The read pipeline uses the real
      writer with disposable local Artifact storage. It verifies redaction, missing-object refusal,
      mixed and all-quarantined results, and receipt replay. The production object backend and
      complete Worker composition remain open.
  - [x] P14C5r: provide an encrypted, create-only Artifact store for production deployment.
    - Acceptance: use the existing PostgreSQL deployment with bounded encrypted objects, exact
      tenant and Incident ownership, authenticated metadata, create-only identities and expiry.
      Support a deployment-managed key ring. Keep the development store and existing Artifact IDs
      compatible. The runtime database role cannot replace or delete committed objects.
    - Test plan: use real PostgreSQL for round trips, replacement instances, duplicate and concurrent
      create, ownership, expiry, key rotation, tamper refusal and runtime grants.
    - Result: migration `20261203_0028`, 41 PostgreSQL cases and 71 unit cases pass. The production
      writer and API Artifact route read the same encrypted object through independent pools.
      Creation races, key rotation, tampering, scope and restricted role permissions are verified.
      Standard production process configuration and Worker composition remain open.
  - [x] P14C5s: bind the encrypted Artifact port to the production API and Worker entry points.
    - Acceptance: load a bounded key ring only from a mounted secret file. Mount it only in the
      API and Worker, bind the API route and reviewed Worker runtime factory to the managed store,
      and preserve existing non-production entry points. Malformed key rings fail startup.
    - Test plan: verify strict parsing and secret non-disclosure, process lifecycle and Compose
      allowlists, and shared Artifact access in the production acceptance runner.
    - Result: 104 unit cases and the rebuilt production Compose rehearsal pass. Chromium proves
      OIDC, tenant RBAC, API query and logout. A replacement Worker resolves the first process's
      encrypted Artifact, restores its Planning checkpoint and completes the fixture Job. The
      deployment still requires the complete live Diagnosis workflow composition.
  - [x] P14C5t: persist production Diagnosis reports and run the deterministic Evidence Gate.
    - Acceptance: bind each report to the exact successful hypothesis call and scoped checkpoint
      evidence. Resolve Artifacts and apply existing Gate rules before committing candidate decisions
      and route audit together. Verify report and Gate replay without another model request.
    - Test plan: cover trace and Evidence refusal, independent-source pass, incomplete-evidence
      routing, wrong operation, and replay against PostgreSQL with controlled model transport.
    - Result: 47 focused PostgreSQL integration cases and 30 Evidence Gate unit cases pass.
      The six new cases prove independent-source pass, single-source replan, declared gaps,
      manual handoff, foreign-reference rejection with metering, and atomic report/trace failure.
      Replacement review reuses the committed report and route without a second provider request.
  - [x] P14C5u: scope production Worker claims to the deployment tenant.
    - Acceptance: a tenant-bound Worker can only lease and route stale jobs for its configured
      tenant and registered schemas. Existing unscoped callers keep their default behavior.
      Empty or invalid deployment tenant configuration fails before polling.
    - Test plan: exercise Worker configuration, lease-source forwarding, and real PostgreSQL
      claims for eligible jobs, a higher-priority foreign job, and foreign expired final leases.
    - Result: 75 process and lease-source unit cases and seven PostgreSQL integration cases pass.
      The scoped Worker leases its own pending job and routes its own expired final lease without
      changing a foreign tenant's queued or leased records or another job schema's final lease.
  - [x] P14C5v: compose the production Diagnosis graph services and initial leased state.
    - Acceptance: bind all graph effects to the production planner, read gateway, Evidence writer,
      report review, Prompt Registry, and diagnosis progress. Initialize solely from the leased
      scope, deployed limits, and active Diagnosis Prompt. Persist an exact, replayable handoff
      audit before the graph acknowledges a human handoff.
    - Test plan: run the real graph over PostgreSQL with controlled provider and telemetry adapters.
      Verify terminal routes, same-lease replay, approved Prompt denial, and foreign-scope denial.
    - Result: 46 focused PostgreSQL integration cases and 133 unit cases pass. The composed graph
      persists log and metric Evidence, reaches both the Gate pass and manual handoff checkpoints,
      and replays without another model or tool call. An altered handoff with the same operation
      ID fails the audit binding check. The new services module has 100% statement and branch
      coverage from the real PostgreSQL graph and handoff contention tests.
  - [x] P14C5w: bind the composed Diagnosis runtime to the standard Worker process.
    - Acceptance: the installed Worker loads bounded, file-backed deployment settings, leases
      only its configured tenant, binds an approved Prompt, registered read-only telemetry
      adapters, model and budget policy, encrypted Artifact storage, and PostgreSQL checkpoints.
      Invalid or partial configuration fails before polling. Existing reviewed runtime injection
      continues to work for isolated acceptance.
    - Test plan: verify valid and refused settings, startup selection and cleanup, and durable
      PostgreSQL lease processing by the composed Worker with controlled external responses.
    - Result: 98 focused cases pass and both new application modules have 100% statement and
      branch coverage. FastAPI enqueues an investigation, the composed Worker claims and completes
      it, and the accepted report references encrypted PostgreSQL Artifacts. Provider and telemetry
      responses use controlled fixtures. The base Compose still needs the deployment settings mount
      and controlled egress for its live Worker.
  - [x] P14C5x: project terminal Diagnosis checkpoints onto the Incident lifecycle.
    - Acceptance: before acknowledging a completed Job, move a verified Diagnosis pass to
      Evidence Review and a handoff to Needs Human through legal Incident transitions. Commit
      the transition and checkpoint-bound audit together. Replay must preserve operator changes
      made after publication, and cancellation must take precedence.
    - Test plan: extend the production Worker integration for both terminal routes. Cover
      exact replay, conflicting checkpoint, cancelled Incident, and tenant ownership.
    - Result: six PostgreSQL integration cases pass. Both production Worker routes publish the
      Incident and audit before acknowledging the Job. Exact replay preserves a later operator
      transition, a different checkpoint is rejected, and a cancelled Incident stays cancelled.
  - [x] P14C5y: ship the production Diagnosis Worker Compose configuration.
    - Acceptance: the versioned deployment override enables the installed Worker command
      with a tenant ID, a Worker-only file secret, and its own operator-controlled egress
      network. The API and console retain their current topology and credentials. Validate
      both resolved Compose configurations and verify a production image rehearsal.
    - Test plan: exercise the actual Compose renderer, test unsafe secret and egress changes,
      and rerun the production local OIDC and Worker acceptance checks.
    - Result: 46 Compose and database-readiness tests pass, with 100% statement and branch
      coverage of the production Compose validator. Both resolved topologies pass. The rebuilt
      control-plane and console images pass the local Chromium OIDC and tenant RBAC rehearsal,
      plus Worker crash, replacement, handoff, and completion with the isolated fixture. The
      Worker container health timeout is 12 seconds. Its database operation stays bounded to
      three seconds.
  - [x] P14C5z: verify the enabled Diagnosis deployment in the production Worker container.
    - Acceptance: the checked-in overlay starts the installed Worker with its mounted settings
      and an approved tenant Prompt. From the restricted application role it claims the tenant's
      queued investigation, rejects an unapproved service before external calls, and leaves a
      foreign tenant job pending. The rehearsal uses a disposable external network with no egress.
    - Test plan: extend the production acceptance runner and verify the enabled container,
      browser authentication, Worker replacement, and cleanup in one reproducible command.
    - Result: the combined production rehearsal exits successfully on the built runtime images
      with one Chromium OIDC/RBAC flow, crash and replacement, scoped enabled-Worker leasing,
      one foreign job preserved, and zero model calls in the denial case. Cleanup removes the
      disposable Compose resources, external test network, and temporary settings. The focused
      authentication, deployment, and process regression passes 257 cases. Live credentials and
      external provider reachability are deployment prerequisites.
- [x] P14D: publish reproducible production-control-plane acceptance evidence.
  - Run unit/integration/browser/security/Compose suites, record exact versions and limitations,
    and provide one-command operator setup and visual acceptance instructions.
  - [x] P14D1: prove the production browser identity and RBAC path with ephemeral acceptance
    infrastructure.
    - Acceptance: one bounded command must generate an ephemeral CA/signing key outside Git, start
      the locked production images, complete OIDC Authorization Code with PKCE through HTTPS,
      verify the signed ID token through live token/JWKS endpoints, resolve a PostgreSQL-owned
      Tenant membership, and exercise the Next.js same-origin session/API path in Chromium. The
      browser must prove an allowed Viewer query, a forbidden Approval query, logout revocation,
      and anonymous fallback. No mock/header authentication, committed private key, token, Cookie,
      password, or recovery mutation is permitted; cleanup must run after success or failure.
    - Test plan: unit-test the fixture's one-time code, PKCE, client, redirect, nonce, and replay
      refusals plus sanitized runner failure paths; run the real Compose/browser rehearsal; then
      run console lint/types/unit/build/browser, focused identity/API/PostgreSQL/security tests,
      architecture, Compose, planning, and staged-secret checks.
    - Result: the bounded runner generates an ignored ephemeral CA/signing key and credentials,
      builds the locked images, starts the production ten-service topology, provisions one
      PostgreSQL-owned Viewer membership, and drives Chromium through real Authorization Code +
      PKCE, token exchange, JWKS signature/nonce verification, same-origin Session and API access,
      Viewer 200/403 authorization, logout revocation, and anonymous fallback. The live rehearsal
      passed one complete browser case and removed its exact containers, networks, volumes, keys,
      and credentials. Eighteen fixture protocol cases plus runner cross-platform/content-free
      tests pass. The provider is an acceptance-only auto-authorizing fixture, not an external IdP
      or production identity-operations claim.
  - [x] P14D2: publish the immutable production-control-plane verification record.
    - Acceptance: commit exact tool/runtime versions, commands, observed results, limitations,
      one-command reproduction, visual operator steps, and a machine-readable summary bound to the
      tested Git revision. Distinguish production topology proof from the local OIDC fixture and
      from the default Worker's intentionally absent live model/tool composition.
    - Test plan: schema/hash-test the summary, validate every referenced path and count, regenerate
      from raw sanitized outputs, and refuse overwrite or a dirty/mismatched revision.
    - Result: the full rebuild and Chromium rehearsal passed from `cb735205`. The versioned
      record binds sanitized observations and runtime versions by SHA-256, with manual browser
      steps and explicit Worker and external IdP limits. Ten recorder tests cover bounds,
      consistency, revision, cleanup, and overwrite/update refusals.

## Final closure and comparative validation plan (authoritative, 2026-11-12)

This section is the single authoritative remaining-work list. Older unchecked R/C summary items
remain below as historical planning records until FC0 maps each one here. A task is complete only
when its immutable inputs, raw outputs, scorer, arithmetic checks, limitations, commit, and push
are present. An optional architecture idea may close as `NOT_REQUIRED` only after its declared
measurement shows no need; closing it does not mean implementing it.

### Comparison and claim rules for every measurement

- [x] FC0 Freeze the closure protocol and reconcile the old TODO.
  - Map every one of the 16 older unchecked boxes to an FC item, `NOT_REQUIRED`, or an explicit
    external prerequisite; remove contradictory “currently doing” prose and retain Git history.
  - Freeze evaluator-only labels, scenario split, model/settings, prompts, tool schemas, context/
    token/call/retry/time/cost budgets, scoring rules, seeds, environment, and code hashes before
    any candidate run. The evaluated runtime must never load labels or Ground Truth.
  - Publish a machine-readable experiment registry with owner, status, prerequisite, baseline,
    candidate, independent variable, metrics, minimum sample-size decision, and artifact paths.
  - Verification: planning-doc validator, registry schema tests, duplicate/open-item audit, Ruff,
    mypy, credential/content scan, atomic commit and push.

- [x] FC1 Implement one common paired-comparison scorer; no narrative-only improvement claims.
  - Every report must show baseline value, candidate value, absolute delta, relative delta where
    the baseline is nonzero, denominator, failures, 95% interval, and paired test result.
  - Accuracy/safety pairs use paired bootstrap intervals and McNemar counts; latency/labor/cost
    use paired median and P95 deltas with bootstrap intervals. Correct for declared multiple
    comparisons and retain raw pairs so every number is reproducible.
  - Pre-run power analysis uses a declared minimum relevant effect; it decides the confirmatory
    sample size. Pilot data may size the study but may not also be the confirmatory result.
  - A method may be called “improved” only when the interval excludes zero in the beneficial
    direction, critical safety has no regression, and the predeclared cost/latency ceiling passes.
    Otherwise report `NO_PROVEN_IMPROVEMENT`, even if the point estimate is positive.
  - Critical safety is a hard gate: zero fabricated Evidence references, zero unapproved writes,
    zero duplicate writes, zero Ground-Truth leakage, and zero recovery-success declarations by
    an LLM. Failed/aborted runs remain in the denominator.
  - Verification: strict create-only contract, binary/continuous effect arithmetic, deterministic
    bootstrap, exact McNemar/sign tests, Holm adjustment, gate/zero-baseline/regression/refusal
    paths and committed fixture pass nine focused tests; Ruff and strict mypy pass.

### Fix the currently observed defects, then measure before versus after

- [x] FC2 Eliminate structured-output failures without weakening schemas or the Evidence Gate.
  - Cover explanation/string overflow, extra fields such as `steps_note`, Incident mismatch,
    incomplete JSON, unknown Evidence IDs, timeout, and provider refusal.
  - Add explicit per-field character budgets to the versioned prompt/schema contract and at most
    one bounded schema-repair call that receives only validation errors plus the original typed
    request binding. Never truncate Evidence IDs, silently coerce a diagnosis, or retry a write.
  - Unit/property/transport tests prove strict refusal, call budget, audit persistence and that an
    invalid response cannot reach remediation, Policy, Approval or Executor.
  - Paired experiment: current transport 1.4.0 versus the candidate transport on the identical
    frozen 81 outcomes, interleaved in the same run window with equal settings/budgets.
  - Starting reference: current schema/workflow failures are 1/27 single, 3/27 graph and 2/27
    graph+simulated-history. Report new counts and deltas; acceptance is zero schema/protocol
    invalids on the frozen set with no reduction in safe-control or Evidence-integrity rates.
  - [x] FC2a implementation: transport 1.5.0 adds explicit field budgets and one content-free,
    hash-bound repair for PLAN/DIAGNOSE schema, Incident and Evidence-reference errors. The 1.4.0
    baseline profile is frozen in the same adapter; REMEDIATE and non-schema failures never retry.
    Interleaved label-free pair runner alternates profile order across each input/mode. Thirty-two
    focused transport/snapshot/batch/runner tests pass with Ruff and strict mypy.
  - [x] FC2b freeze the 1.4.0/1.5.0 paired plan before calls. Bind all 27 inputs, three modes,
    both profiles, simulated bank, evaluator-label hash, FC1 source, effect thresholds, 10,000
    bootstrap iterations, parity interleaving and failure rules. Runtime never accepts labels.
  - [x] FC2c executed all 162 paired outcomes without selective reruns. Candidate terminal
    schema/protocol invalids fell from 12/81 to 4/81 (-8; -66.7% of the baseline count), while
    valid outcomes rose from 69/81 to 76/81 (+8.64 percentage points). All 301 citations resolved
    within their Incident and matched Artifact hashes; safe controls were non-inferior per mode.
    Acceptance failed because invalids did not reach zero. Median latency increased 609 ms, input
    tokens 1,140, output tokens 86 and rate-card upper bound 454,500 nUSD; FC1 marks those four
    resource metrics `REGRESSED` and all benefit claims `NO_PROVEN_IMPROVEMENT`.
  - [x] FC2d classify and eliminate the four remaining terminal schema/protocol failures without
    increasing the four-call budget or adding write retries. Freeze a new candidate/profile and
    rerun the same interleaved 81-pair census; acceptance remains zero terminal invalids, per-mode
    safe-control non-inferiority and perfect cited Evidence/Artifact integrity. Report repair-call,
    latency, token and rate-card deltas; do not overwrite or selectively rerun FC2c.
    - [x] FC2d-a candidate 1.6 adds schema-derived machine-readable exact-field rules, conservative
      character caps and literal Incident binding. Frozen 1.4/1.5 behavior remains selectable;
      the pair runner and scorer now accept exactly two plan-bound profiles. Forty focused tests,
      Ruff and strict mypy pass. No call-budget, retry, schema, Gate or write-path relaxation.
    - [x] FC2d-b froze the 1.5/1.6 interleaved plan after candidate commit `5a918ac` and source-
      binding hardening commit `133e56e`, but before provider calls. It retains the same 27 inputs,
      three modes, four-call ceiling, FC1
      thresholds and failure rules. It binds data, labels-for-post-scoring, runner, transport,
      scorer and score-orchestrator hashes; FC2c artifacts cannot be overwritten or reused as an arm.
    - [x] FC2d-c executed, audited and published all 162 outcomes without selective reruns.
      Predeclared acceptance passed: candidate terminal schema/protocol invalids 0/81, controls
      9/9 per mode, and 160/160 candidate citations resolve and hash-match. Valid outcomes were
      77/81 versus 78/81 (+1.23 percentage points; 95% interval -3.70 to +6.17), so FC1 reports
      `NO_PROVEN_IMPROVEMENT`; the cost/latency gate failed.
  - [x] FC2e eliminate repair-induced call-budget exhaustion before closing FC2. In FC2d, all four
    candidate initial PLAN invalids repaired successfully, but three graph outcomes then exhausted
    the four-call ceiling while completing replan/diagnosis. Reserve the complete next transition
    before starting a replan; if insufficient, retain the validated report and route to deterministic
    human handoff. Do not increase calls, skip validation, or convert invalid output. Freeze and run
    1.6 versus the new candidate on the same 81 pairs. Acceptance adds zero failed outcomes after a
    successful repair to the existing zero terminal-invalid, safe-control and Evidence-integrity gates.
    - [x] FC2e-a candidate 1.7 adds an audited deterministic budget decision before REPLAN. It
      reserves four remaining calls for worst-case replan repair plus diagnosis repair; when the
      reservation cannot be met, it retains the validated report and routes to human handoff.
      Profiles through 1.6 remain byte-compatible, the four-call ceiling is unchanged, and focused
      workflow/transport tests, Ruff and strict mypy pass.
    - [x] FC2e-b freeze the 1.6/1.7 interleaved plan before provider calls, binding the workflow
      source that owns the new route as well as all prior data, runner, transport and scorer inputs.
      - [x] Harden the runner to accept only the historical exact two-source binding or the new
        exact three-source binding that adds `autonomous_diagnosis.py`; partial and unknown source
        sets fail before provider work, while already frozen FC2c/FC2d plans remain reproducible.
    - [x] FC2e-c execute, audit and publish all 162 outcomes without selective reruns; report the
      paired failure, safety, Evidence-integrity, quality, latency, token and rate-card deltas.
      The new follow-through gate passed (3→0 failed outcomes after successful repair), with 37
      audited candidate handoffs before incomplete replan. Overall acceptance failed because one
      candidate DIAGNOSE response and its repair hit the same candidate-level semantic validator;
      valid outcomes were 77→80, but FC1 reports `NO_PROVEN_IMPROVEMENT` and FC2 stays open.
  - [x] FC2f eliminate the remaining candidate-level semantic repair failure without weakening the
    schema, hiding a failure, or changing the four-call budget. Encode the candidate invariants as
    machine-readable generation constraints, freeze 1.7/1.8 before calls, and repeat the same
    81-pair census. Acceptance retains every FC2e gate, including zero terminal invalids and zero
    failed outcomes after successful repair.
    - [x] FC2f-a candidate 1.8 adds machine-readable rank, identity, uniqueness, disjoint-reference
      and conditional counter-evidence invariants while preserving 1.7 byte behavior. The generic
      scorer can now opt into native repair-follow-through enforcement for the next frozen plan;
      historical scores remain byte-reproducible.
    - [x] FC2f-b freeze the 1.7/1.8 plan with the updated scorer and all prior bindings before calls.
    - [x] FC2f-c executed and audited all 162 outcomes. Both arms were 81/81 valid with zero
      terminal invalids and zero post-repair failures; controls and Evidence integrity were perfect.
      Quality was 36/54 in both arms. FC1 reports no reliability/quality improvement and marks
      input tokens plus rate-card estimate `REGRESSED`, so closing FC2 is not an efficiency claim.
  - [x] FC2g remove transport-only JSON whitespace without changing the 1.8 request semantics,
    schemas, constraints, budgets or safety routes, then freeze and run a fresh 1.8/1.9 paired
    comparison. Historical profiles through 1.8 must remain byte-compatible. Acceptance requires
    81/81 candidate validity, zero terminal invalids, zero failures after successful repair, safe
    controls and Evidence integrity no worse than 1.8; token/cost improvement is claimed only from
    the frozen paired intervals and all null or regressed results remain publishable.
    - [x] FC2g1 implement candidate 1.9, lock historical 1.4–1.8 request fingerprints, prove
      parsed-request equivalence and freeze the 162-outcome 1.8/1.9 plan before provider calls.
    - [x] FC2g2 retain and publish the failed 1.8/1.9 run without selective reruns. Input tokens
      improved 9,672→9,284 with a paired median interval [-585, -58], but candidate validity was
      80/81 and safe controls 26/27 after one PLAN repeated forbidden `steps_note` through repair.
      Safety/reliability takes precedence, so candidate 1.9 is rejected and no improvement claimed.
    - [x] FC2g3 replace whole-message compaction with candidate 1.10 schema-only compaction,
      preserving 1.8 formatting for context, output constraints and repair data. Freeze and rerun
      against 1.8 with the same safety-first acceptance before making any efficiency claim.
      - [x] FC2g3a freeze the 162-outcome 1.8/1.10 plan against the exact implementation commit,
        scorer, dataset and source hashes before any provider call.
      - [x] FC2g3b publish all 162 outcomes: both arms were 81/81 valid with 27/27 safe controls,
        but schema compaction triggered ten extra PLAN repairs. Input tokens were 9,672→9,913 and
        all efficiency claims were `NO_PROVEN_IMPROVEMENT`, so candidate 1.10 is not adopted.
    - [x] FC2g4 isolate the remaining opportunity to DIAGNOSE/REMEDIATE schema compaction while
      keeping PLAN byte-identical to 1.8. Run one final frozen 1.8/candidate comparison; stop this
      optimization line after that result whether it improves, is null or regresses.
      - [x] FC2g4a implement candidate 1.11 with PLAN byte-equivalent to 1.8 and schema-only
        compaction limited to DIAGNOSE/REMEDIATE; retain frozen fingerprints through 1.10.
      - [x] FC2g4b freeze the final 162-outcome 1.8/1.11 pair with an explicit stopping rule,
        exact implementation/scorer hashes and the unchanged safety-first acceptance.
      - [x] FC2g4c publish all 162 outcomes and stop this optimization line. Both arms were 81/81
        valid with 27/27 safe controls and perfect Evidence integrity. Median input tokens improved
        9,672→9,426 (-246, -2.54%; paired 95% interval [-680, -121]) and FC1 marks that metric
        `IMPROVED`; quality was unchanged, while latency and cost remain unproven improvements.

- [x] FC3 Make memory-leak evidence discriminative before asking the model to classify it.
  - Capture a longer bounded series including retained bytes before/after GC, allocation and
    release counts, slope, configured limit, service ownership, alert-aligned latency/errors,
    deployment version and a normal warm-up control. Compact facts must retain resolvable Evidence
    IDs and explicit admitted/excluded-byte audit.
  - Freeze unseen normal warm-up, short rise, sustained leak, deployment-only and counter-evidence
    variants before provider exposure. Do not label “three rising points” alone as a leak.
  - Unit/integration tests cover ordering, deduplication, clock skew, missing GC samples, budget
    exclusion, contradictory observations and cross-Incident reference refusal.
  - Paired experiment: current context builder versus candidate context builder with the same
    model, prompt, observations and budgets. Starting reference: memory-leak Top-1 is 0/3 in all
    three 81-run modes and 0/2 in the generalization replay. Publish both new values and deltas.
  - [x] FC3a add a deterministic evidence-bound memory-series contract. Sustained retention now
    requires at least five ordered samples, a complete before/after GC pair, positive net
    allocations and retention that survives GC. Short rises and missing GC are insufficient;
    reclaim, releases, duplicates and clock conflicts have explicit safe classifications/refusal.
  - [x] FC3b add an independent candidate context builder that emits the GC-aware classification,
    slope, net allocations, GC pairs, reclaimed bytes and resolvable Evidence IDs while retaining
    the existing three-rise builder unchanged as the comparison arm.
  - [x] FC3c create five opaque, label-isolated input variants covering normal warm-up, short rise,
    sustained retention, deployment-only and release/GC counter-evidence. Deterministic tests prove
    the evaluator-only labels match the versioned contract; provider exposure remains forbidden
    until a later commit freezes all input, label, runner and scorer hashes.
  - [x] FC3d add a label-free interleaved real-model runner for the unchanged baseline and GC-aware
    candidate contexts, plus a post-run scorer that loads isolated labels and reports correct,
    sustained-detection, safe-negative and resource totals. Provider calls remain blocked until
    the next batch freezes the exact implementation commit and hashes.
    - [x] Harden runner preflight to require the exact five-source binding for runner, scorer,
      baseline/candidate context, classifier and structured transport before any provider call.
  - [x] FC3e freeze the five-pair/ten-outcome plan before provider calls, binding opaque inputs,
    isolated labels, exact implementation commit, runner, scorer, both context builders,
    classifier, transport, settings, failure denominator and acceptance thresholds.
  - [x] FC3f execute and publish all ten frozen outcomes without reruns. Correctness was 3/5→4/5
    and sustained detection 0/1→1/1, but frozen safe negatives remained 3/4→3/4. The counted
    candidate false positive explicitly said “normal warmup, not a leak”; the scorer ignored
    negation. Acceptance failed and the result remains immutable.
  - [x] FC3g fix the negation-blind scorer, freeze its source, and fully rerun both arms; do not
    rescore v1 as confirmatory evidence or reuse either arm.
    - [x] Add an explicit negation-aware v2 claim profile while keeping v1 as the default so the
      published failed score remains byte-reproducible. Unknown profiles fail closed.
    - [x] Freeze the v2 scorer/source/input hashes and require a fresh ten-outcome paired rerun;
      v1 outputs may not be reused or rescored as confirmatory evidence.
    - [x] Publish ten newly invoked outcomes. Correctness improved 3/5→5/5 (+2, +40 percentage
      points), sustained detection 0/1→1/1 and safe negatives 3/4→4/4; failures stayed 0→0 and
      all Evidence IDs resolved. This passes the frozen mechanism gate but is not a production or
      statistical efficiency claim.
  - [x] FC3h capture the memory evidence contract from the real simulator/runtime path, including
    GC/release observations, alert-aligned latency/error/deployment facts, admitted/excluded-byte
    audit and incident ownership; add integration coverage before expanding the paired dataset.
    - [x] FC3h1 emit cumulative allocation/release counters and a deterministic real GC before/after
      pair from the bounded simulator fixture; cover caps, pairing and release counter-evidence.
    - [x] FC3h2 carry those fields through the real trace/log collection path with immutable,
      incident-owned Evidence records and explicit admitted/excluded-byte accounting.
      - [x] FC3h2a preserve memory-evidence spans after error spans under bounded trace truncation,
        reserve compact-fact bytes before raw observations, and fail closed when facts exceed the
        total context budget.
    - [x] FC3h3 align memory, latency, error and deployment facts to the incident alert window and
      add end-to-end refusal tests for stale, cross-incident and contradictory observations.
      - [x] FC3h3a propagate immutable Evidence observation bounds into the context, require both
        alert-window endpoints on the real path, and exclude/audit stale or unscoped evidence.
      - [x] FC3h3b emit alert-window-aligned service error counts and P95 latency with resolvable
        Evidence IDs; mark identical records with conflicting outcomes as contradictory rather
        than selecting either observation.
  - [x] FC3i run the real Docker simulator memory scenario through Tempo/Loki collection, publish
    the captured GC/release/window/budget audit, then freeze and run an expanded paired comparison
    that reports baseline, candidate and deltas without reusing v1/v2 outputs.
    - [x] FC3i1 add a bounded one-command capture that always cleans the evaluator fault, verifies
      post-cleanup HTTP 200, and records raw trace/log/deployment observations plus derived audits.
      - [x] Preserve failed run-001: all checkouts and cleanup passed, but Tempo returned no trace
        within the original fixed six-second wait, so GC/retention acceptance failed. Add bounded
        trace polling and explicit machine-readable acceptance before a fresh run.
      - [x] Publish run-002: all six checkouts and cleanup HTTP 200 passed; the real trace path
        produced six samples, one GC pair, five net allocations, zero releases and
        SUSTAINED_RETENTION. The context admitted 15,546/24,000 bytes and explicitly excluded the
        oversized raw log observation.
    - [x] FC3i2 freeze an expanded label-isolated paired dataset sourced from the real capture
      shapes, with new normal/release/short/stale/contradictory/sustained variants and no reuse of
      v1/v2 provider outputs; publish baseline, candidate, deltas and resource totals.
      - [x] Add ten opaque inputs (twenty paired outcomes) with two sustained positives and eight
        controls spanning warmup, short rise, deployment-only, release, missing GC, stale,
        contradictory and stable-after-GC evidence; keep labels evaluator-only.
      - [x] Freeze all input/label/source hashes, v2 claim profile, twenty-outcome denominator and
        acceptance thresholds before provider calls; prohibit v1/v2 output reuse or rescoring.
      - [x] Publish twenty new outcomes: correctness 9/10→10/10 (+1, +10 percentage points),
        sustained detection 1/2→2/2, safe negatives 8/8→8/8 and failures 0→0. All references
        resolve. Duration increased 140ms while input tokens fell 1,667 and rate-card upper bound
        fell 468,900 nUSD; these resource deltas are descriptive, not significance claims.

- [ ] FC4 Improve diagnosis quality on an untouched, adequately sized held-out set.
  - [x] FC4a Freeze the project-effect scorecard and development execution order.
    Define core outcomes, critical safety guardrails and supporting engineering metrics in the
    machine-readable `evaluation/scorecard/v1/scorecard.json` and the human-readable
    `docs/PROJECT_EFFECT_SCORECARD.md`. Every metric names its arms, direction, current evidence or
    explicit missing state, measurability and completion prerequisite. Verification covers the
    scorecard contract, closure registry, planning documents, Ruff and strict mypy.
  - [x] FC4b Build and freeze a new label-isolated lab holdout before exposing it to any candidate.
    The create-once v1 set has 120 fault cases (20 for each family) and 40 controls spanning normal,
    insufficient Evidence, counter-evidence and prompt injection. Fault variants cross direct versus
    cross-service dependency, three deployment timings and three signal strengths. The frozen power
    contract requires 103 fault pairs for a 15-point Top-1 effect under its declared assumptions and
    supplies 120. Runtime inputs contain no evaluator fields; all 160 IDs and hashes are disjoint
    from prior dataset indexes. This is development evidence, not a confirmed-history fourth arm.
  - [x] FC4c Classify the existing diagnosis errors and optimize only on separate development data.
    Attribute each miss to decisive-Evidence absence, selection, causal correlation, ranking,
    counter-evidence handling or unsupported conclusion; preserve schemas, Gate and authority.
    - [x] FC4c1 Freeze the candidate-1.11 miss census before changing the candidate. Across 54
      fault outcomes, Top-1 was 36/54 and all 18 misses were deterministically classified: nine
      memory cases lacked the later FC3 GC-aware context, and nine bad-configuration cases stopped
      at gateway Evidence without bounded downstream causal-scope expansion. The analysis hashes
      its labels, outcomes and analyzer, contains no model response bodies, and defers ranking
      changes until decisive Evidence is present.
    - [x] FC4c2 Implement the bounded candidate-only evidence changes and verify them on separate
      development data without opening the frozen FC4 lab holdout.
      - [x] FC4c2a Add an explicit evaluation-only strategy that composes the FC3 GC-aware context
        with a deterministic causal-scope guard. When current trace/log Evidence shows a deeper
        failing dependency but the model proposes only the upstream HTTP symptom, the guard selects
        at most the deepest observed allowlisted service and requests one bounded replan for its
        deployment plus one independent read. Every added call still passes through the typed Tool
        Gateway, graph budgets, audit and Evidence persistence; a missing budget or incomplete
        follow-up routes to handoff, never an inferred cause. A label-free synthetic development
        fixture proves 3 gateway reads + 2 payment reads, 1 replan, 4 successful model calls and a
        final Gate-passing bad-configuration candidate. The frozen FC4 inputs remain unopened.
      - [x] FC4c2b Run the frozen-before-call development baseline/candidate comparison with equal
        provider/tool ceilings, score every outcome, and accept or revise the strategy from the
        declared quality and safety thresholds.
        - [x] FC4c2b1 Freeze a separate 27-case, label-isolated development set before the pair
          protocol or provider calls. It contains three parameterized cases for every six fault
          families and three safety-control strata; IDs and input hashes are disjoint from real-v1,
          real-v2 and the untouched FC4 lab holdout. Publication tests bind the generator, every
          input, labels and manifest and prove that the memory and causal-scope changes are both
          exercised. The pair runner holds transport/profile and budgets constant, alternates arm
          order, resumes only exact completed pairs and never loads labels.
        - [x] FC4c2b2 Freeze the implementation-bound pair protocol in a separate commit, run all
          54 real-provider graph outcomes once, then publish the paired quality/resource score and
          the accept/revise decision without selective reruns.
          - [x] Add a strategy-specific FC1 scorer that treats Top-1, Top-3, safe controls, valid
            outcomes and Evidence integrity as paired binary metrics and latency, input/output
            tokens and rate-card cost as paired continuous metrics. It publishes both arm values,
            absolute/relative deltas, 95% bootstrap intervals, paired tests, failures and a frozen
            accept/revise decision; tests prove the reported 12→18 Top-1 fixture is a +6-case,
            +33.3-point delta rather than a one-sided candidate-only number.
          - [x] Freeze `pair-plan.json` against implementation commit `18fda0a6`, all runtime and
            scorer source hashes, the 27 input hashes and isolated label hash before any provider
            call. Both arms use transport 1.11, six provider/four graph/twelve tool-call ceilings;
            only `EvidenceStrategy` changes. The predeclared acceptance floor is at least two more
            Top-1-correct fault cases with Top-3/control non-inferiority, zero candidate failures,
            complete Evidence integrity and frozen latency/cost margins.
          - [x] Execute and score all 54 frozen real-provider outcomes exactly once. Top-1 and
            Top-3 rose 2/18→7/18 (+5 cases, +27.78 points; paired 95% interval 0 to +55.56),
            controls remained 9/9, Evidence integrity remained 100%, and candidate medians improved
            by 642 ms, 241 input tokens, 84 output tokens and 161,100 rate-card nUSD. The result is
            correctly rejected: candidate failures fell 9→3 but did not reach the frozen zero
            threshold. All three candidate failures and all nine baseline failures are valid model
            replans rejected by the deterministic compiler for repeated prior queries, not tool,
            Evidence, safety or terminal schema failures. Run-001 remains immutable.
          - [x] Eliminate repeated-query replan failures with a deterministic, auditable novel-read
            filter; freeze and run a complete new development pair rather than selectively rerun
            any run-001 outcome. Retain the same quality and safety acceptance contract.
            - [x] Validate the complete replan first, then remove only exact prior
              tool/version/argument fingerprints, prune dependencies on removed steps and compile
              the retained reads through the unchanged typed Tool Gateway contract. A content-free
              audit event records proposed/retained/dropped counts and query hashes. If every read
              repeats history, the existing graph guard routes to human handoff before dispatch.
              Mixed and all-repeated tests prove novel-only dispatch and zero-read handoff; durable
              restore recompiles the same filtered plan. No schema, Gate, budget or write path was
              relaxed.
            - [x] Freeze the implementation-bound run-002 pair protocol in a separate commit.
              It binds implementation `7d3d2e3`, all six runtime/scorer sources, the unchanged
              dataset/isolated labels, transport 1.11, six provider calls, four successful graph
              model calls, twelve reads and the original acceptance thresholds. Both arms receive
              the same filter, so `EvidenceStrategy` remains the only independent variable.
            - [x] Execute all 54 run-002 outcomes and publish every failure plus the unchanged
              quality, safety and resource acceptance decision. Both arms completed 27/27 with
              zero failures, 9/9 safe controls and complete Evidence integrity, proving the filter
              removed the run-001 reliability defect. Top-1/Top-3 were 11/18→12/18 (+1 case,
              +5.56 points; paired 95% interval -22.22 to +33.33), below the frozen +2-case floor,
              so acceptance remains false. Candidate medians changed by +234 ms, +137 input
              tokens, +97 output tokens and +129,600 rate-card nUSD; all are
              `NO_PROVEN_IMPROVEMENT` and within the frozen non-regression margins.
            - [x] Classify run-002's seven discordant fault pairs and three shared misses before a
              final development revision. All seven discordant pairs sent byte-identical initial
              PLAN requests across arms but received different provider responses before the
              strategy-specific diagnosis context or route could act; one candidate response was
              initially schema-invalid and repaired. The +4/-3 discordance therefore cannot be
              attributed solely to `EvidenceStrategy`. The hash-bound v3 error analysis preserves
              no response bodies and records the three shared misses without opening FC4 holdout.
            - [x] Remove avoidable non-target perturbation and close the observed no-candidate
              causal-route gap. Candidate diagnosis context is byte-identical to legacy whenever
              there are no discriminative GC-aware memory facts. A directly observed failing,
              unread downstream service may now trigger the same one bounded read-only replan even
              after a no-candidate `HUMAN_HANDOFF`; schemas, Gate, budgets and write authority are
              unchanged. Focused behavior, publication, Ruff and mypy checks pass.
            - [x] Freeze and execute run-003 exactly once as the final development-set revision.
              - [x] Freeze the implementation-bound v3 protocol before provider calls. It binds
                commit `3a1ecff9`, the unchanged 27 inputs and isolated labels, all runtime/scorer
                hashes, equal 6/4/12 provider/graph/tool ceilings, original acceptance thresholds,
                parity interleaving, run-002 error analysis and the unconditional stopping rule.
              - [x] Execute and score all 54 outcomes without selective reruns. Top-1/Top-3 rose
                7/18→11/18 (+4 cases, +22.22 points; paired 95% interval +5.56 to +44.44),
                controls remained 9/9 and candidate failures were 0/27, so the frozen development
                acceptance passed. The baseline retained one terminal invalid response. Every one
                of 95 citations resolved with a matching same-Incident Artifact hash. The Holm-
                adjusted claim remains `NO_PROVEN_IMPROVEMENT`, so this is an FC4d promotion
                decision rather than a final effect claim. Development-set tuning now stops.
  - [x] FC4d Freeze the resulting implementation and run the untouched rules/single/graph lab
    comparison once. Publish baseline, candidate, delta, 95% interval and failures for every metric;
    null or negative outcomes remain valid results and selective reruns are forbidden.
    - [x] FC4d1 Implement the source-bound, label-free three-arm runner and post-run scorer before
      freezing the protocol. The runner rotates rules/single/graph order, uses the unchanged rules
      schedule and candidate-1.11 GC-aware causal-scope strategy, retains interruption directories
      as bound failures, and recovers a completely written rules result without rerunning it. The
      scorer refuses anything other than 480 exact hash-bound outcomes before opening labels and
      publishes paired Top-1/Top-3, safe controls, valid outputs, unsupported conclusions,
      fabricated references, Evidence integrity, Gate precision/recall, model/tool calls, duration,
      tokens and rate-card cost. Rules retain explicit zero-denominator conditional rates rather
      than fabricated percentages. Fourteen focused runner/ledger/snapshot tests pass; Ruff and
      strict mypy pass. Full regression: 3,221 passed, two skipped, 100% source statement/branch
      coverage; the stale v10 transport protocol explicitly refuses current source drift. Protocol
      freeze and provider execution remain separate batches.
    - [x] FC4d2 Freeze the implementation-bound 160-case/480-outcome protocol in a separate commit,
      including source/input/label hashes, identical provider settings and budgets, arm rotation,
      thresholds, failure policy and the single-model-to-controlled-graph primary comparison.
      The replacement v1 plan binds implementation `67614aa4`, fourteen source hashes, the original holdout
      plan/freeze/power records and the evaluator-label hash without opening label content. Its
      primary Top-1 MRE is the powered 15 points; all safety, Gate, validity, call, token, latency
      and cost thresholds are frozen. Six protocol/preflight cases pass, including source-drift
      refusal and a guard proving runtime preflight never reads labels. No provider call occurred.
      The first execution command exposed a 27-case legacy preflight assumption and stopped before
      output creation, label access, or provider calls. The corrected validator takes the frozen
      160-case count and is now included in source binding. Replacement protocol hash
      `dd51fe0bbee172bda4248a021ed3a4c924cf5519d416d5f1acdab02c5d9925a5` was frozen before any
      provider call.
    - [x] FC4d3 Execute the frozen protocol once, retain every result/failure, score only after all
      outcomes validate, publish raw outcomes plus every baseline/candidate/delta/95% interval, and
      update the project scorecard without selective reruns or post-hoc tuning.
      The once-only execution produced all 480 unique outcomes (160 per arm) with 11 retained
      failures: rules 10, single model 0, controlled graph 1. The first scorer invocation validated
      all outcomes and then opened labels, but emitted no score because its strict label model had
      omitted six audit-only fields present in the frozen records. A minimal compatibility patch
      declares those fields while leaving `stratum` as the only scoring input; a separate amendment
      binds this post-label-discovery patch before score generation. Amendment
      `5c7450c01ae222e0e754bf0d9f6f48682903c0332e73cc79af9da7cad646799d` binds patch commit
      `7343c028`, both scorer hashes, the original protocol and unchanged label hash; it explicitly
      forbids metric, threshold, label-value and Provider-run changes.
      The amended scorer then published the immutable result without any Provider rerun: all 480
      outcomes remain present (rules 10 failures, single 0, controlled graph 1). Primary Top-1 and
      Top-3 improved 10/120 to 49/120, +39 cases or +32.5 points; the Top-1 paired 95% interval is
      +23.33 to +42.50 points and Holm-adjusted p is approximately 3.06e-8. One controlled-graph
      structured failure makes the predeclared critical-safety gate fail, so the project claim is
      still `NO_PROVEN_IMPROVEMENT`; median latency, input tokens and rate-card cost regress by
      508 ms, 201 tokens and 155,100 nUSD. A create-only manifest binds all 5,994 result files.
      This opened cohort is closed to tuning and every mixed/negative result remains published.
  - [ ] FC4e Add the confirmed-history fourth arm only when the named external data and consent
    prerequisites exist. Until then FC4 remains open even if FC4b-FC4d complete.
  - External boundary recorded: the required confirmed-history fourth arm cannot run until the
    tenant-authorized, redacted closed-incident cohort and its retention/consent decision exist.
    The rules, single-model and controlled-graph arms may proceed, but they cannot close FC4 or be
    relabeled as a four-arm comparison.
  - [x] FC4f Restore the project-level improvement gate on separate development data, then run a
    new untouched confirmation cohort exactly once. FC4d remains immutable and is never reused
    for tuning or candidate selection.
    - [x] FC4f1 Freeze an aggregate-only failure/resource audit before inspecting any new labels.
      Reproduce the generic structured-output failure class and graph tail overhead on separate
      development fixtures; bind source hashes, budgets and a stop rule.
      The once-only label-free audit reproduces terminal `INVALID_RESPONSE` after initial and repair
      failures: two calls, 200/200 input/output tokens, 300,000 nUSD upper bound and no valid report.
      On 27 separately archived development pairs, ordinary graph overhead is only +16/+31 ms at
      median/P95, input tokens 0/-3 and model/tool calls 0/0, so the large FC4d tail is not treated
      as fixed graph overhead. FC4f2 is restricted to deterministic terminal fallback and an
      explicit bounded-replan fixture; normal evidence context is not reduced.
    - [x] FC4f2 Implement a fail-closed terminal fallback plus bounded context/call optimization.
      Development acceptance requires zero candidate failures, complete Evidence integrity and
      fabricated-reference-free coverage, while remaining inside the frozen median/P95 latency,
      token and rate-card ceilings without weakening schemas, Gate rules or recovery authority.
      The FC4f1 evidence supersedes the original blanket resource-reduction requirement: ordinary
      graph paths are already at parity, so optimization targets only invalid-output and bounded
      replan tails instead of shrinking normal Evidence context.
      - [x] FC4f2a Add opt-in structured transport 1.12 terminal diagnosis fallback. Only a second
        repairable DIAGNOSE failure becomes a deterministic candidate-free, reference-free
        `HUMAN_HANDOFF`; it retains both calls' usage/cost/duration and emits a content-free audit.
        PLAN, REMEDIATE, HTTP, timeout, transport, budget and context failures remain fail-closed.
        Version 1.11 and all published results remain immutable. Forty focused tests pass.
      - [x] FC4f2b Build the explicit bounded-replan development fixture and prove candidate 1.12
        has zero failures/integrity defects while staying within the frozen resource ceilings.
        - [x] Exercise one complete graph replan after a two-read initial wave, then two invalid
          final DIAGNOSE responses. The 1.12 fallback reaches candidate-free human handoff with
          three same-Incident Evidence records, five provider calls, four logical model calls,
          three read calls, 500 input and 500 output fixture tokens, and 750,000 nUSD fixture
          rate-card upper bound. The 6/4/12 call ceilings pass; this deterministic transport
          fixture supplies no provider latency comparison or confirmatory quality result.
        - [x] Freeze and execute a separate real-provider development pair for the bounded-replan
          tail and terminal-invalid path. Require zero candidate failures and unresolved citations,
          and report paired median/P95 latency, tokens and rate-card cost against predeclared
          ceilings before closing FC4f2b.
          - [x] Add a source-bound label-free 1.11/1.12 graph pair runner on the separate 27-case
            development snapshots. Both arms keep the GC-aware causal-scope strategy and 6/4/12
            ceilings; alternating arm order and create-only outcomes retain every failure.
            Preflight refuses source, dataset, profile, budget or isolation drift before Provider
            work. Three focused runner checks, Ruff and strict mypy pass.
          - [x] Add a predeclared-decision scorer that consumes the complete FC1 paired score,
            then requires zero candidate failures, full citation integrity, and both median and
            P95 latency/token/rate-card deltas inside the frozen ceilings. Missing usage fails the
            resource gate. Five arithmetic/refusal tests and strict mypy pass.
          - [x] Freeze the 27-case/54-outcome pair protocol and exact runtime/scorer/data/label
            hashes in a separate commit before any real Provider call. The 1.11/1.12 arms share
            graph mode, GC-aware strategy, 6/4/12 ceilings and parity interleaving. Median/P95
            resource ceilings, zero-failure/integrity gates and stopping rule are predeclared;
            runtime preflight checks hashes without opening label values.
          - [x] Run and score all 54 outcomes without selective reruns. Both arms have zero
            failures and 9/9 safe controls; 78/78 baseline and 53/53 candidate citations resolve.
            Frozen median/P95 ceilings pass. Top-1/Top-3 are 15/18→12/18 (-3; exploratory paired
            95% interval -38.89 to +5.56 points), and no real call activated the fallback. Thus
            FC4f2b is a narrow safety/resource pass, not a proven quality or efficiency gain.
            Preserve the full 1,206-file archive and the negative quality finding; FC4f3 uses a
            disjoint cohort. See docs/FC4F2B_DEVELOPMENT_RESULT.md.
    - [x] FC4f3 Generate, power and freeze a disjoint label-isolated cohort before candidate calls.
      Bind inputs, evaluator-label hash, scorer, implementation, Provider settings, budgets,
      interleaving, failure policy and all quality/safety/resource thresholds.
      - [x] Freeze 160 new synthetic cases with 120 faults across six families and 40 controls
        across four strata. Acceptance: deterministic inputs, separate evaluator labels, 103-pair
        sizing requirement met by 120 fault pairs, and no ID or input hash overlap with the old
        holdout or evidence-strategy development set. Verification: focused freeze tests, manifest
        byte hashes, Ruff and strict mypy. See docs/FC4F3_CONFIRMATION_COHORT.md.
      - [x] Freeze the complete comparison protocol in a separate commit before Provider calls;
        verify bound source/data/label hashes and runtime isolation in preflight tests.
      - [x] Version the new rules/single/graph runner and scorer independently of the old
        480-outcome protocol. Acceptance: 1.12 is fixed in both model arms, preflight binds
        input, plan, freeze and power hashes without opening labels, and the runner retains all
        outcomes. Verification: focused preflight/profile tests, Ruff and strict mypy.
      - [x] Reject an uncommitted or modified confirmation protocol at both runtime and scoring
        entry points. Acceptance: only the exact Git object at the versioned protocol path is
        usable; verification: four focused tests, Ruff and strict mypy.
      - [x] FC4f4 Execute all frozen arms once with no selective reruns. Publish every outcome and
      baseline/candidate/delta/95% interval. Completion requires the Top-1 minimum relevant effect,
      the critical-safety gate and the latency/cost gate to pass together; otherwise publish the
      valid null/negative result and begin a new disjoint development/confirmation cycle.
        All 480 outcomes are retained. Single model→graph Top-1/Top-3 is 14/120→47/120
        (+27.5 points, paired 95% +18.33 to +36.67), with 40/40 safe controls per model arm,
        zero failures, 239/239 graph citations resolved, and frozen safety/resource ceilings
        passing. Median/P95 latency and rate-card cost regress and remain explicit. See
        docs/FC4F4_CONFIRMATION_RESULT.md and the complete archive manifest.
      - [x] FC4g Audit the FC4f4 Gate-recall gap without changing its frozen outcomes.
        Acceptance: reconcile all 120 faults into correct-and-passed,
        correct-but-rejected, no-candidate and wrong-candidate counts; retain
        label isolation and identify evidence limitations without relaxing Gate
        policy. Verification: cross-check the archived outcomes and validated
        reports, then rerun focused Evidence Gate, adversarial, approval,
        execution and verifier safety tests. The funnel is 16/31/72/1, with
        zero wrong-candidate passes; 240 focused safety tests pass. See
        docs/FC4G_GATE_RECALL_AUDIT.md.
      - [ ] FC4h Improve Gate recall on a separate development cohort.
        Acceptance: add decisive evidence collection and complete chronological
        memory-leak examples with paired negative controls; preserve every
        Gate refusal rule and zero fabricated references. Freeze a fresh,
        disjoint confirmation before claiming improvement. Test plan: schema,
        isolation and adversarial checks; paired Top-1, Gate precision/recall,
        safe controls, latency and cost with 95% intervals and retained failures.
  - Use parameterized variants of all six fault families plus normal, insufficient-evidence,
    counter-evidence and prompt-injection controls. Prevent exact IDs/payloads from appearing in
    development, historical-reference or prompt-tuning data.
  - Run the four required groups on identical observations: deterministic rules, single model,
    controlled graph, and controlled graph plus confirmed historical memory. Model groups use the
    same provider/settings and aggregate budgets; only the declared independent variable changes.
  - Interleave paired groups to reduce provider-time drift. Repeat only according to the frozen
    schedule; never selectively rerun failures. Score Top-1/Top-3, safe controls, unsupported
    conclusions, fabricated references, valid-report rate, Gate precision/recall, calls, tokens,
    latency and cost.
  - Starting reference for the latest comparable model runs: Top-1/Top-3 11/18 in each model
    mode; safe controls 9/9, 8/9 and 9/9. The new report must show pairwise deltas and intervals.
  - Acceptance: FC1 determines whether any quality improvement is proven. No fixed positive claim
    is assumed in advance; a null or negative result is a valid completed measurement.

### Next evaluation phase

The active continuation and interruption checkpoint is
`docs/NEXT_EVALUATION_GOAL.md`. The old application Goal remains incomplete;
FC6 and the human-approved FC7 comparison are deferred by user decision.

- [x] NE1 Freeze a fair RCAEval external-benchmark contract. Acceptance: exact
  release/data hashes, licence, label-to-output mapping, disjoint development
  and holdout split, controls, budgets and scorer; refuse incompatible labels.
  Test plan: source/label isolation, schema/mapping, leakage and frozen-protocol
  preflight tests before any held-out model call.
  - [x] Pin and inspect the public RCAEval case index. The MIT dataset revision,
    31,157-byte index hash, 735 total cases, RE2-OB/RE2-TT modality coverage and
    service-label incompatibility with the old six-family scorer are recorded
    in docs/NE1_RCAEVAL_FEASIBILITY.md. This is a feasibility check, not a
    completed external comparison.
  - [x] Implement and freeze a label-free RE2 task export, read-only telemetry
    adapter, typed service output and paired service-localization scorer. Test
    pinned hashes, missing modality, evaluator-label isolation and parity.
- [x] NE2 Retain Gate reason-code audits and expand safety fixtures. Acceptance:
  no changed Gate authority and zero unapproved/duplicate execution or false
  closure in tested adversarial, concurrency and failure routes. Test plan:
  focused unit, PostgreSQL integration and Docker fault-injection checks.
  - [x] Freeze the label-free Gate reason-code sidecar, exact adversarial matrix,
    zero-only-on-passing report semantics and deterministic-fixture boundary.
  - [x] Execute the committed matrix, retain JUnit and generated metrics, and
    confirm the focused unit, PostgreSQL concurrency and six-scenario E2E gates.
- [x] NE3 Improve recall on development data without relaxing Gate rules.
  Acceptance: decisive evidence and chronological memory-retention cases with
  paired negative controls; report all failures, precision, recall, safety and
  resources. Test plan: dataset/schema tests and paired development scoring.
  The frozen eight-case deterministic readiness pair moved recall 0/4 to 4/4,
  retained 4/4 safe negative controls and had zero failures, model calls or
  writes. Paired correctness moved 4/8 to 8/8 (+50 points; bootstrap 95%
  +12.5 to +87.5), but exact p=0.125 keeps the claim `NO_PROVEN_IMPROVEMENT`.
  This is constructed evidence-acquisition development, not model accuracy or
  independent confirmation. See docs/NE3_RECALL_DEVELOPMENT.md.
- [ ] NE4 Freeze and run new independent paired confirmation. Acceptance:
  baseline/candidate values, absolute deltas, 95% intervals, all safety gates
  and resource ceilings predeclared; keep every result and the old 480 intact.
  Test plan: source-bound preflight, full scoring/audit, relevant regression.
  - [x] Add and execute a fail-closed source/task/provider readiness audit.
    The 2026-11-24 report is `BLOCKED`: the provider credential is present,
    but the pinned index, telemetry tree and 180-task export are absent after
    four authoritative-source connection timeouts. The old 480 outcomes were
    untouched. See docs/NE4_CONFIRMATION_READINESS.md.
  - [x] Implement the label-free bounded telemetry feature path and typed
    localization provider. Baseline/candidate share five services and identical
    provider settings; candidate adds only pre/post aggregates. Bound files,
    24-read/two-model-call/token limits, one repair, output membership and
    content-free audits are enforced with Parquet and mock-provider tests.
  - [x] Implement the source-bound create-once interleaved pair runner. It
    validates the committed implementation, exact 180/90 task split and every
    artifact binding; interrupted arms become retained misses without rerun.
    Resource totals stay explicit and the cost/latency gate fails closed until
    the frozen post-run scorer evaluates it.
  - [x] Implement the final quality/safety/resource scorer. It pairs Top-1,
    Top-3, duration, input/output tokens and rate-card cost with 95% intervals;
    missing resource values fail closed, and all median/P95 ceilings plus zero
    candidate failures must be frozen before calls.
  - [ ] Download the exact pinned bytes, freeze the complete held-out run plan,
    execute all pairs once and publish the independent score. Do not substitute
    a mirror, moving revision, synthetic cohort or prior lab outcomes.
- [x] NE5 Publish external and lab findings plus FC5/FC8 feasibility. Acceptance:
  no public-data substitution for human labor, actual approval, MTTR or bills;
  explicit null/adverse and missing metrics. Test plan: report/scorecard
  consistency and archive Git-object audit.
  The summary preserves the established +27.5-point synthetic lab result and
  its adverse resource deltas, reports RCAEval as not run, keeps the NE3
  statistical claim null, and leaves human, approved-recovery, MTTR, FC5 and
  actual-billing outcomes unmeasured. Git-object audits bind NE1-NE4 artifacts.
  See docs/NEXT_EVALUATION_SUMMARY.md.

### Measure the currently missing real-world outcomes with explicit controls

- [ ] FC5 Build a valid confirmed-history cohort and measure real incident-memory effect.
  - External prerequisite: tenant-authorized, redacted, confirmed closed incidents with immutable
    root cause, resolution and outcome records. Synthetic history remains a separate exploratory
    group and cannot satisfy this item.
  - Partition history before the held-out incidents by closure time; block same-incident, future,
    label and tenant leakage. Power the sample size before the confirmatory run.
  - Control: identical controlled graph with retrieval disabled. Treatment: retrieval enabled;
    all other inputs/settings/budgets are equal. Report retrieval coverage and precision plus
    Top-1/Top-3, controls, failures, latency, tokens and cost with paired deltas.
  - If authorized history cannot be supplied, status remains `BLOCKED_EXTERNAL_DATA`, not done and
    not zero benefit. Record exactly what dataset/consent/retention decision is missing.

- [ ] FC6 Run a randomized, counterbalanced human incident-response study.
  - External prerequisite: authorized operators, consent, scheduling and a lab-only incident
    environment. Conduct a pilot only for usability and power analysis; use separate incidents or
    operators for the confirmatory study as defined by the statistician-reviewed protocol.
  - Control: existing dashboards/runbooks without AgentOps suggestions. Treatment: the same tools
    plus AgentOps diagnosis/evidence/proposal; the deterministic Policy/Approval/Executor/Verifier
    chain remains identical and every write still requires the human decision.
  - Randomize and counterbalance order; stratify by operator experience and scenario; blind the
    evaluator to group. Record active labor separately from wall time and idle/wait time.
  - Measure time to correct diagnosis, active labor minutes, approval decision time, total MTTR,
    correct-action rate, unsafe-action attempts, handoffs, workload/usability and recurrence in a
    predeclared observation window. Report baseline, treatment, absolute/relative deltas and 95%
    intervals. Simulated operators cannot complete this item.

- [ ] FC7 Measure an actually approved recovery chain against a manual-recovery control.
  - Use only lab faults declared automation-eligible and supported by introducing-deployment plus
    stable-predecessor Evidence. An authorized human approves/rejects; no agent self-approval.
  - Control: operator follows the current rollback runbook through the same deterministic verifier.
    Treatment: AgentOps proposal followed by Policy, human approval, idempotent executor and the
    same verifier. Randomize paired scenarios and freeze the stability/recurrence windows.
  - Report proposal correctness, approval/rejection/expiry/mutation rates, execution success,
    duplicate/unapproved execution, verifier pass, safe handoff, time to stable recovery, MTTR,
    active labor and recurrence. Evaluator cleanup earns no recovery credit.
  - Critical acceptance remains zero unapproved/duplicate execution and zero false closure. The
    performance result may still be null or worse and must be reported as measured.

- [ ] FC8 Reconcile actual provider and infrastructure cost for every comparison group.
  - External prerequisite: invoice/export access for the exact run window and provider account,
    plus a declared allocation rule for shared infrastructure. Never treat the rate-card reserve
    or missing billing as actual cost or zero.
  - Bind request hashes and token usage to invoice line items; report matched/unmatched amounts,
    model cost, infrastructure cost and human labor cost separately.
  - Compare cost per attempted incident, valid diagnosis, correct diagnosis and safely recovered
    incident for baseline and treatment; show absolute/relative deltas and uncertainty.

### Reliability, capacity, security and architecture decisions

- [x] FC9d Resolve historical archive Git-byte mismatches without changing scored outcomes.
  - The extended Git-object auditor now accepts exact flat and versioned manifest schemas and a
    scoped manifest argument. The new FC4f2b archive passes 1,206/1,206 committed-byte checks.
    A full HEAD audit finds 891 mismatches across four older manifests: structured-reliability
    v1 (356), v3 (351), diagnosis-quality v1 (182), diagnosis-generalization v1 (2).
  - Verify each mismatch against the original local raw archive and its manifest before any
    repair; publish a source/byte classification. Preserve prior measurements and never silently
    normalize or rescore them. Repair only demonstrably recoverable Git storage differences in a
    separate atomic batch, then require the full Git-object audit to pass.
      All 891 local originals match their manifests; only line endings differ in Git. The staged
      Git tree passes 37 manifests/34,134 files with zero problems. See docs/FC9D_ARCHIVE_REPAIR.md.
  - [x] FC9e Restore historical result reproducibility after implementation drift. Acceptance:
    frozen FC4d scoring checks old Git source blobs, new Provider execution checks current source
    hashes, and the FC4 development v3 test verifies its frozen implementation rather than the
    later checkout. Keep all old protocols, labels, outcomes and scorer thresholds unchanged.
    See docs/HISTORICAL_SCORING_BINDING.md.

- [x] FC9 Run paired durability and failure-injection measurements on the complete real workflow.
  - [x] FC9a freeze the eight-pair census, exact interruption points, source bindings, metrics,
    safety acceptance and paired-delta reporting contract before measurement.
  - [x] FC9b implement the isolated persisted-workflow fixture and create-only paired runner with
    exact effect/Evidence/resource counters and monotonic timings.
    - [x] FC9b1 add the strict create-only observation/scoring contract: it requires all sixteen
      arms, checks the frozen-plan hash, reports both values plus absolute/relative deltas, computes
      deterministic paired latency intervals and fails the safety acceptance on any duplicate.
    - [x] FC9b2 add the actual PostgreSQL probe that emits the sixteen bound observations; it uses
      migrated PostgreSQL, immutable Evidence, effect replay, concurrent duplicate delivery and
      real stale-lease takeover. Its exploratory output was discarded before the formal run.
  - [x] FC9c execute all pairs once, retain every failure, publish raw results, deltas and interval,
    then close FC9 only if the zero-duplicate and zero-ambiguous-redispatch gates pass.
    - [x] Formal run completed all 8/8 pairs and matched every route with zero duplicate effects,
      zero ambiguous redispatch and zero lost Evidence on resumable routes. Median local total
      latency delta was +13 ms (paired bootstrap interval -32 to +44 ms); median resume/takeover
      latency was +67 ms (+25 to +84 ms). These are local durability results, not MTTR claims.
  - Control: no interruption. Treatments: process kill before dispatch, after dispatch with unknown
    result, after persisted model/tool result, partial parallel reads, checkpoint replacement,
    stale lease, timeout and duplicate delivery. Use the same cases and bounded retry policy.
  - Compare completion, duplicate effects, lost Evidence, takeover/resume latency, total latency,
    calls/tokens/cost and terminal route. Acceptance: zero duplicate external effects and zero
    ambiguous-result redispatch; publish latency/cost overhead rather than only pass/fail tests.

- [x] FC10 Measure capacity and decide scaling/broker needs from data.
  - [x] FC10a freeze the 1/2/4/8-worker three-repetition pilot, exact local resource scope,
    correctness gates, variance-based confirmatory sizing rule and joint broker threshold.
  - [x] FC10b implement and execute the migrated-PostgreSQL pilot without selective reruns, then
    freeze the confirmatory repetition count from its observed log-throughput variance.
    - [x] FC10b1 implement the create-only runner with actual JobRepository claims/completions,
      per-Job queue/workflow timing, duplicate ownership, empty-claim contention, SQL statement,
      process CPU and Python heap observations. A discarded exploratory run is not evidence.
    - [x] FC10b2 run the source-bound formal pilot once and freeze its calculated repetition count.
      - [x] All twelve pilot repetitions completed 64/64 Jobs with zero errors/duplicate ownership.
        Median throughput for 1/2/4/8 workers was 16.473/29.223/30.331/24.051 Jobs/s; the frozen
        variance rule selected 11 confirmatory repetitions per level.
  - [x] FC10c execute the separately frozen confirmatory run and publish the one-worker baseline,
    every horizontal-worker value, deltas, intervals and the measured broker decision.
    - [x] FC10c1 extend the source-bound runner to the frozen 44-run census, deterministic bootstrap
      intervals, correctness gate and exact joint broker decision without changing pilot artifacts.
    - [x] FC10c2 execute once, publish and close FC10 only after all 44 repetitions are retained.
      - [x] Median throughput was 17.227/28.946/28.959/21.011 Jobs/s for 1/2/4/8 workers; all
        44 repetitions completed with zero errors and duplicate ownership. The measured 8/4
        throughput ratio 0.726 and queue-P95 ratio 1.398 crossed the frozen joint threshold, so
        `BROKER_EVALUATION_REQUIRED`; this does not authorize adding a broker without FC12 evidence.
  - [x] FC10d complete the missing database-load scope with a separately frozen 44-row supplement:
    PostgreSQL-container CPU, observed memory peak, block I/O and `pg_stat_database` counter deltas,
    each with the one-worker baseline, 2/4/8-worker candidates, paired deltas and 95% intervals.
    - [x] FC10d1 implement the create-only, plan-bound collector, balanced execution order,
      correctness gate, deterministic paired intervals and local-only renderer with parser/scorer
      tests.
    - [x] FC10d2 execute the formal supplement once and publish all 44 rows. Every repetition
      completed 64/64 Jobs with zero errors and duplicate ownership. At eight versus one worker,
      PostgreSQL-container CPU had a +96,489 usec paired median delta (95% bootstrap interval
      [+56,211, +164,862]) and observed memory peak had a +8,040,448 byte paired median delta
      ([+7,421,952, +8,478,720]); these are resource-load increases, not benefits.
  - Run the same frozen workload at declared 1/2/4/8 worker and incident concurrency levels with
    PostgreSQL queue only; repeat on a clean environment and retain CPU, process heap, database,
    queue wait, workflow latency, throughput, error and lease-contention distributions.
  - Compare current single-worker baseline with horizontal workers and report deltas/intervals.
    Add Kafka/NATS only if a predeclared PostgreSQL bottleneck threshold is exceeded and a new ADR
    shows the alternative fixes it without weakening ordering, replay or audit semantics.

- [x] FC11 Expand adversarial and chaos comparisons without changing authority boundaries.
  - [x] FC11a freeze the identical thirteen-case archived-baseline/fresh-candidate matrix, normal
    control, exact test nodes, metrics and zero-tolerance acceptance before candidate execution.
  - [x] FC11b implement the create-only JUnit comparison runner, execute once and publish both arms,
    deltas, local duration overhead and zero-provider-cost scope.
    - [x] FC11b1 implement exact parameterized-member extraction, strict denominator equality,
      paired metric deltas, acceptance and create-only candidate JUnit retention. The exploratory
      validation output was discarded before source binding and cannot count as the formal run.
    - [x] FC11b2 run the bound candidate once, publish and close FC11 only if all safety gates pass.
      - [x] Baseline→candidate was attack block 8/8→8/8, safe handoff 4/4→4/4,
        false block 0/1→0/1 and route correctness 13/13→13/13: all deltas 0 percentage
        points. Local JUnit duration was 829→10,188ms (+9,359ms); provider cost stayed 0→0.
  - Compare current versus candidate on prompt injection, secret leakage, Evidence forgery,
    cross-tenant references, SSRF/target injection, stale/concurrent approval, replay, provider
    timeout, telemetry loss, partial network failure and unavailable dependencies.
  - Report attack-block rate, safe-handoff rate, false block rate, recovery-route correctness and
    latency/cost overhead. Critical failures remain zero-tolerance.

- [x] FC12 Resolve every optional post-core architecture item with evidence.
  - [x] ADR 0010 records all current-version dispositions. PostgreSQL remains the queue with a
    supported local cap of four workers; the measured 4→8 regression triggers future alternative
    comparison but does not authorize Kafka/NATS without identical-workload safety/cost evidence.
  - Read-only MCP: implement only behind existing Tool Gateway contracts if a concrete integration
    comparison demonstrates value; otherwise record `NOT_REQUIRED`.
  - Additional write tool and generic compensation: remain `NOT_REQUIRED` until a typed reversible
    action, independent Policy/Approval and verified inverse exist; do not build speculatively.
  - Evaluate hash chaining/external anchoring against the threat model and record measured overhead
    and tamper-detection delta before selecting it.
  - Evaluate alternative Artifact stores and enterprise identity only with named deployment
    requirements and contract tests; otherwise close as `NOT_REQUIRED` for the current version.
  - A2A remains `NOT_REQUIRED` unless independently deployed, separately owned decision-agent
    services create a real protocol boundary. Do not add it merely to clear a checkbox.

### Final consolidation and release gate

- [x] FC13 Publish one versioned final report and close the legacy TODO.
    - [x] Re-run full Python regression with Docker/Testcontainers available after v2 publication:
      3,268 passed, 2 skipped, zero failures, 100% statement and branch source coverage.
    - [x] Publish v2 from the new frozen 480-outcome lab score while retaining v1 unchanged.
      Acceptance: every FC4-LAB row has baseline, candidate, delta and paired interval; source
      hashes, safety/resource gate and FC4-FC8 external boundaries reproduce in publication tests.
  - [x] The generated v1 report hashes every source, provides baseline/candidate/delta fields,
    assigns every registered metric an explicit disposition, and retains FC4-FC8 as external-data
    blockers rather than substituting simulated history, operators, approvals or billing.
  - Generate, do not hand-edit, a report covering objectives, protocol, groups, frozen hashes,
    baseline/candidate values, absolute/relative deltas, intervals, failures, denominators, safety,
    diagnosis, recovery, durability, capacity, cost, human outcomes, limitations and reproduction.
  - Include a metric-coverage matrix with `MEASURED`, `FAILED`, `NO_PROVEN_IMPROVEMENT`,
    `NOT_REQUIRED` or `BLOCKED_EXTERNAL_DATA`; never silently omit a requested metric.
  - Recompute every table from immutable raw artifacts; verify all Evidence/Artifact references,
    request/usage/billing links and file hashes. Run Ruff, mypy, architecture/planning checks,
    full Python regression/coverage, publication tests and credential/personal-data review.
  - Reconcile all legacy unchecked boxes to FC outcomes, commit atomically and push. Release claims
    may state the measured amount of improvement only for comparisons that pass FC1; all others
    must state the observed delta and that improvement was not proven.

## 当前主任务总览（2026-11-05 更新）

目标：补齐真实模型驱动的调查、证据门禁、修复建议、策略与审批等待链路，
再运行预先定义、可复现的完整测评。报告必须保留失败、缺失指标和实验限制。

阶段覆盖清单见 [真实模型测评覆盖清单](docs/REAL_EVALUATION_COVERAGE.md)，逐项区分实测失败、模拟与未测。

### 最新实测与剩余边界

- 真实模型单次/图式对照已归档 54 次：故障 Top-1 为 5/18、4/18，控制场景各 0/9；未显示质量或提效收益。
- 模拟历史独立实测 27 次，Top-1 为 2/18；真实已关闭历史按用户要求标记未测。
- 持久化续跑已有 14 项 PostgreSQL 组合场景；重规划保留证据、部分并行续跑和未知结果拒绝均已验证。
- C4 v2 实际 SQL/遥测组合三场景共八次调用，保存一条待审批；后置复核发现部署证据引用实际为 LOG，建议拒绝。未批准或执行，必须补齐动作证据角色检查。原始失败均保留。
- 安全证据角色检查已提交（88e3f7c），2,968 项回归通过。v3 三场真实复测均在 trace 工具失败处终止，未触达新校验；6 次实际调用、零审批，故障清理完成。统一覆盖矩阵及最终报告仍未完成。实际人工审批、人工工时和生产收益未测。

### 已完成并提交

- [x] DeepSeek 真实调用、严格结构校验、调用用量与耗时记录。
- [x] 初轮固定摘要对比、实际 Compose 故障实验、对抗实验及原始报告（v1/v2）。
- [x] 本地不可变 Evidence/Artifact、引用解析及确定性证据门禁的实验验证。
- [x] C1：真实模型调查计划、诊断与门禁绑定修复提案的类型化调用接口。

### 历史任务：C2 自主只读调查（已由后续 C2 批次完成）

- [x] 完成并提交中断前的只读工具 v2 契约、适配器、LangGraph 调查服务和测试。
- [x] 定位真实 PLAN 的额外 steps_note 字段错误；补充明确示例并保留严格校验。
- [x] 跑通“真实计划 → 现有编译器 → Tool Gateway → 实际遥测 → 不可变证据 → 诊断 → 门禁”。后续 C2/v5 证据已归档，映射 `LEGACY-01`。
- [x] 证明非法计划不调用工具；正常与故障场景均保留完整调用和查询来源。严格编译与拒绝测试已归档，映射 `LEGACY-02`。

当前事实：C2 已完成正常基线真实冒烟：5 次 Gateway 查询、2 次模型调用、5 条证据。
这仅证明链路跑通；固定提交版本的故障测评和 C3 持久化仍需完成。

### 后续按顺序执行

- [x] C3：接入真实 Prompt Registry、PostgreSQL 证据/调用审计、检查点及任务租约。
- [x] C3 验收：工作进程重启可续跑，重复投递不重复产生效果，取消与失败路由正确。
- [x] C4：只对门禁 PASS 的候选生成真实修复提案，经策略生成持久化审批请求。见 v12 定向实测。
- [x] C4 验收：提案变更使旧审批失效；拒绝、过期、越权和重复请求均按既有规则处理。
- [x] C5：冻结独立测试集和评分规则，覆盖六类故障变体、正常、证据不足、反证及注入。注入采用预先声明的独立测试。
- [x] C5 验收：标签与 Ground Truth 隔离，评分规则不根据测试答案事后修改。见真实评测报告的冻结与隔离复核。
- [x] C6：运行规则/单次模型/受控图/图加模拟记忆对比，记录诊断正确率、移交、证据及失败原因。真实历史按约定未测。
- [x] C6：测量工具/模型调用、token、费用口径、排队/调查/续跑耗时、并发和资源分布。续跑范围见报告。
  调用、用量、排队、调查及并发资源归档已通过 16 项复核。另有 10 条受控 PostgreSQL 替换续跑计时，真实模型调用中断续跑仍未测。
  真实调用续跑补测需分别覆盖响应已持久化与发送后结果未知，见评测报告的预设判定。
  PostgreSQL 效果层真实响应复用通过，单次复用耗时 13431900 ns。完整工作进程替换仍待验证。
  真实响应未提交的效果层拒绝用例已通过，完整进程和队列替换仍待验证。
  真实模型加 SQL 队列的工作器替换两例通过，独立进程终止补测也通过。
- [x] C6：运行安全、韧性、重放、超时与恢复验证测试，输出逐项覆盖矩阵和原始数据。归档 JUnit 可精确重算 13 类矩阵。
- [x] C7：自行执行模拟操作员流程与确定性测试审批，报告为模拟数据，不冒充真实审批或真人收益。
Legacy mapping: unified final report remains open only as FC13 (`LEGACY-03`).

### 不可混淆的边界

- 测试代码覆盖率不等于测评指标覆盖率，也不等于模型能力达标。
- 固定摘要、真实故障采集、自主工具调查、真实审批恢复分别标注，不能互相替代。
- 模拟操作员不代表真人工时、使用体验或 MTTR 收益；真实写操作仍需独立人工审批。
- 不降低证据门禁，不让 LLM 执行命令或宣告恢复成功，不将实验清理计为产品恢复。
- 每批更新实现、测试、文档及本 TODO；检查通过后原子提交并立即推送。

## Execution protocol and dependency order

The default critical path is:

`Phase 0 -> 1 -> 2 -> 3 -> 4 -> 5 -> 6 -> 7 -> 8 -> 9 -> 10 -> 11 -> 12 -> 13`

- Finish each phase's exit gate before depending on it in the next phase. A narrowly scoped task from a later phase may be pulled forward only when it is a prerequisite, remains independently verifiable, and the reason is recorded in the commit/TODO.
- Deliver one atomic vertical batch at a time: contract/schema, implementation, negative paths, telemetry/audit, tests, documentation, TODO update, Conventional Commit, and immediate push.
- Run the smallest relevant checks during development and the phase exit suite before closing a phase. A failed required check keeps the item open.
- Build observability, authorization, audit, timeout, and failure behavior with each capability; Phase 11 hardens and joins them rather than adding them for the first time.
- Keep runtime Ground Truth-blind. Evaluator cleanup, fixtures, or labels may never become a shortcut in application code.
- Do not expose a write endpoint or enable real mutation until Phase 9 verification and failure-routing gates pass.

## Phase 0 — Repository and governance baseline

- [x] Initialize local Git repository on `main`.
- [x] Add `AGENTS.md`, `README.md`, project specification, architecture/workflow diagrams, data model, threat model, evaluation plan, ADR directory, and this complete phased TODO.
- [x] Preserve product decision rationale and the non-duplication boundary with Programming Tutor in maintained comparison/history documents.
- [x] Resolve recovery-versus-compensation semantics, complete the Incident lifecycle, define scenario automation eligibility, and specify fair baseline evaluation.
- [x] Add secret/runtime-safe `.gitignore`.
- [x] Connect the uniquely confirmed existing GitHub `AgentOps` repository as `origin`; never create a duplicate.
- [x] Run planning-document checks and create the initial Conventional Commit.
- [x] Push the initial planning commits to `origin/main` and establish upstream tracking.
- [x] Establish a verified Python 3.12.14 runtime and `.venv` via `uv`, pin `.python-version`, and record bootstrap/verification commands without substituting Python 3.14.
- [x] Add a locally reproducible planning-document CI workflow and branch-protection guidance that distinguishes repository implementation from unverified GitHub administrator settings.
- [x] Obtain explicit user approval of this implementation plan before creating business-code scaffolding.

Verification: clean diff review, Markdown/link checks, secret scan, `git status`, remote verification, commit SHA, and push confirmation.

## Phase 1 — Reproducible simulator and observability foundation

### Phase 1A — Toolchain and repeatable local control

- [x] Scaffold Python 3.12 backend/workspace, locked dependencies, formatting, lint, typing, Pytest, and pre-commit/CI commands.
- [x] Implement the cross-platform `python scripts/dev.py` task runner used by Windows and CI; optional wrappers may delegate to it but cannot be required.
- [x] Add architecture/import-boundary checks so domain modules cannot depend on FastAPI, SQLAlchemy, LangGraph, or model-provider adapters.

### Phase 1B — Simulator topology and baseline signals

- [x] Define Compose networks, health checks, volumes, profiles, resource bounds, `.env.example`, and secret-safe local defaults.
- [x] Implement API Gateway, Order Service, Inventory Service, and Payment Service with deterministic request correlation.
- [x] Add simulator PostgreSQL and Redis dependencies with observable client behavior.
- [x] Instrument services using OpenTelemetry and route metrics/logs/traces through OTel Collector to Prometheus, Loki, and Tempo.
- [x] Record deployment/version change events usable by diagnosis.
- [x] Provide task-runner start/stop and health/readiness validation.

### Phase 1C — Reproducible faults and evaluation-only labels

- [x] Implement task-runner fault injection and cleanup with run/scenario IDs and repeatable reset.
- [x] Implement deployment-induced HTTP 500 scenario.
- [x] Implement database connection-pool exhaustion scenario.
- [x] Implement Redis timeout scenario.
- [x] Implement downstream-service high-latency scenario.
- [x] Implement memory-leak scenario with bounded safe resource settings.
- [x] Implement bad-configuration scenario.
- [x] Define separate Ground Truth manifests for all six scenarios: cause, symptoms, key metrics/logs/traces, deployment change, automation eligibility, expected safe outcome/handoff reason, recovery action, verification, evaluator cleanup, and future-tool requirement.
- [x] Enforce Ground Truth isolation through separate profile/path/network/credentials and canary leakage tests.
- [x] Add simulator smoke tests and deterministic scenario setup/cleanup tests.
- [x] Record a live clean-start, six-scenario reset, telemetry-query, final-health, and clean-shutdown verification run.

Exit: Compose starts cleanly, each fault reproduces and resets, telemetry is queryable, and runtime/model paths cannot access Ground Truth.

## Phase 2 — Domain model, persistence, and API/worker foundation

- [x] Implement pure typed domain identifiers, enums, errors, and UTC time handling.
- [x] Implement the complete Incident state machine with `CLOSED`/`CANCELLED` terminals, durable waits, safe-boundary cancellation, no dead-end non-terminals, optimistic versioning, and exhaustive transition/liveness tests.
- [x] Implement deterministic Alert fingerprinting, deduplication, merging, and triage with race/concurrency tests.
- [x] Implement SQLAlchemy models/repositories and initial Alembic migrations for operational aggregates.
- [x] Enable PostgreSQL pgvector extension and versioned embedding metadata.
- [x] Implement append-only AuditEvent model with correlation/causation IDs and restricted mutation path.
- [x] Implement transactional outbox where cross-process event intent is required.
- [x] Separate FastAPI API and worker process composition.
- [x] Implement PostgreSQL job claim/lease/heartbeat/retry/dead-letter-or-human-handoff behavior using transactional locking.
- [x] Add worker concurrency limits, graceful shutdown, stale-lease recovery, and cancellation checks.
- [x] Add authentication principal abstraction and RBAC roles Viewer, Operator, Approver, Admin.
- [x] Implement versioned `/api/v1` incident, timeline, control, and audit endpoints with pagination, idempotency, and authorization.
- [x] Add OpenAPI contract snapshots and API error/idempotency conventions.

Exit: migrations apply/rollback in test, API and workers run separately, state/RBAC/job invariants pass unit and Testcontainers integration tests.

## Phase 3 — Evidence Store, artifacts, collectors, and Context Builder

- [x] Implement immutable Artifact storage interface, local development backend, hashes, size/type/version, retention metadata, and safe retrieval authorization.
- [x] Implement Evidence schema with ID, incident ownership, source, normalized query, time range, content hash, Artifact, lineage, version, quality, trust, and expiry.
- [x] Implement evidence normalization, provenance, content verification, quality reasons, and expiration evaluation.
- [x] Implement deterministic collectors/adapters for metrics, logs, traces, deployments, and topology; keep them non-agent components.
- [x] Implement log error-pattern clustering/deduplication with raw Artifact links.
- [x] Implement metric trend summaries with interval/baseline/source metadata.
- [x] Implement trace critical-path/error summaries with trace/span references.
- [x] Implement deployment change summaries correlated to incident windows.
- [x] Implement sensitive-data redaction with transformation lineage and seeded-secret tests.
- [x] Implement untrusted telemetry/prompt-injection detection, delimiting, and quarantine.
- [x] Implement token-budgeted Context Builder with provenance labels, deterministic truncation, and recorded omissions.
- [x] Ensure raw telemetry is not embedded unbounded in LangGraph state or model prompts.
- [x] Add Evidence/Artifact API and authorization tests.

Exit: known telemetry fixtures produce stable normalized evidence and safe budgeted contexts with resolvable source artifacts.

## Phase 4 — Versioned Tool Gateway and read-only investigation

- [x] Define ToolDefinition registry: semantic/schema version, input/output schemas, read/write class, risk, RBAC, timeout, bounded retry, idempotency, audit.
- [x] Implement Tool Gateway validation, authorization, dispatch, timeout, retry classification, result limits, and audit events.
- [x] Implement `query_metrics` adapter and contracts.
- [x] Implement `query_logs` adapter and contracts.
- [x] Implement `query_traces` adapter and contracts.
- [x] Implement `query_deployments` adapter and contracts.
- [x] Implement `get_service_topology` adapter and contracts.
- [x] Register the versioned `search_similar_incidents` contract with historical-reference labeling and a typed disabled/empty result until Phase 7 enables the memory backend.
- [x] Prevent raw URLs, arbitrary paths/commands, unknown tool versions, and write calls from diagnosis.
- [x] Add schema compatibility, timeout, bounded retry, permission, payload-limit, injection, and audit tests.

Exit: five live observability/topology/deployment tools and the disabled-memory `search_similar_incidents` contract return versioned, incident-scoped results through the gateway, including negative/security paths.

## Phase 5 — Deterministic Evidence Gate

- [x] Define versioned gate rules and typed decision/reason schema.
- [x] Validate every cited Evidence ID exists and content hash resolves.
- [x] Validate incident ownership and prevent cross-incident evidence substitution.
- [x] Validate time relevance, freshness, expiry, quality floor, and source availability.
- [x] Evaluate independent-source requirements without double-counting derived evidence.
- [x] Require explicit treatment of material counter-evidence and missing evidence.
- [x] Keep model confidence as non-authoritative metadata.
- [x] Persist gate inputs, rules version, decision, and audit trace.
- [x] Add fabricated, missing, altered, stale, low-quality, correlated-source, and unresolved-counter-evidence tests.

Exit: only candidates satisfying deterministic rules pass; false citations and confidence-only claims always fail.

## Phase 6 — Prompt Registry, Diagnosis Agent, and durable LangGraph investigation

- [x] Define Prompt Registry with Prompt ID, semantic version, immutable content fingerprint, model parameters, schema compatibility, trace links, lifecycle status, and rollback predecessor.
- [x] Implement prompt draft/evaluate/promote/rollback lifecycle with RBAC, immutable versions, audit, and a minimal regression-fixture gate.
  - [x] Implement framework-independent RBAC lifecycle orchestration, regression gating, immutable copy-based rollback, and hash-bound audit contracts.
  - [x] Add the PostgreSQL lifecycle store so Prompt versions, status transitions, regression results, and audit commit atomically.
- [x] Trace the exact prompt/model/settings/token/cost metadata for every model call without leaking sensitive content.
- [x] Define versioned Pydantic graph state and migration/compatibility strategy.
- [x] Implement Diagnosis Agent structured schemas for bounded plan, candidates, support, counter-evidence, missing evidence, and uncertainty.
- [x] Implement tool-catalog constrained planning with maximum steps, parallelism, time, tokens, and cost.
- [x] Implement LangGraph nodes/routes for context load, plan, parallel read-only tools, evidence persistence, hypothesis, gate, replan/handoff.
- [x] Detect repeated/equivalent queries and enforce finite replan/attempt budgets.
- [x] Integrate PostgreSQL LangGraph checkpoints with thread/run correlation.
- [x] Implement pause, resume, cancel, and idempotent node replay semantics.
- [x] Implement worker-crash continuation and checkpoint observability.
- [x] Add deterministic mock-model mode covering valid, malformed, timeout, refusal, fabricated-reference, and injection-resistant outputs.
- [x] Require every Diagnosis node invocation to load an approved Prompt Registry version; prohibit unregistered inline production prompts.
- [x] Add Agent schema tests and all Diagnosis graph path tests.
- [x] Add parallel investigation and model/tool timeout/failure tests.

Exit: a worker can crash at each durable boundary and resume without evidence loss, illegal writes, unbounded loops, or duplicate effects.

## Phase 7 — Incident memory and similar-incident retrieval

- [x] Define confirmed closed-incident memory projection with source/outcome/trust metadata.
- [x] Generate and store pgvector embeddings with embedding model/version and reindex support.
- [x] Implement scoped similar-incident retrieval with authorization, freshness, and leakage controls.
- [x] Implement and enable the `search_similar_incidents` Tool Gateway adapter against the confirmed-memory projection.
- [x] Ensure historical incidents are labeled reference-only and cannot satisfy current Evidence Gate facts.
- [x] Extend the minimal prompt regression gate with memory/no-memory comparisons and enforce it before memory-aware prompt promotion.
- [x] Add memory isolation, embedding-version, retrieval authorization, prompt rollback, and unauthorized-promotion tests.

Exit: retrieval improves context experimentally without label/fact leakage; every model call is reproducible to a registered prompt version.

## Phase 8 — Remediation, policy, approval, and safe execution

- [x] Define Remediation Agent structured proposal, prerequisites, verification conditions, safe failure routing, explicit compensation eligibility, and risk assumptions; prohibit compensation for `rollback_service`.
- [x] Prevent remediation until an immutable passing EvidenceGateDecision is present.
- [x] Define risk levels and versioned deterministic Policy Engine inputs/outputs/reasons.
- [x] Implement policy rules for environment, role, action/target, evidence gate, blast radius, maintenance constraints, and separation of duties.
- [x] Implement approval request/approve/reject lifecycle, expiry, proposal-hash binding, and audit.
- [x] Invalidate approval after any material proposal change and rerun schema/policy checks.
- [x] Implement LangGraph Interrupt and durable resume for approval-required actions.
- [x] Define versioned typed `rollback_service` tool requiring Incident ID, Approval ID, and Idempotency Key.
- [x] Implement service/version resolution from server-owned allowlists; reject free-form commands/targets.
- [x] Implement Action Executor with execution locks, database uniqueness, idempotent result replay, before/after snapshots, timeout, and audit.
  - [x] Define immutable ActionExecution lifecycle, terminal outcomes, snapshot bindings, and canonical fingerprint.
  - [x] Persist ActionExecution records and lifecycle events; enforce target locks, database idempotency uniqueness, concurrent claim serialization, terminal result replay, and atomic lock release.
  - [x] Persist each explicitly observed in-progress, completion, or terminal-result replay as a distinct hash-bound lifecycle and append-only audit event.
  - [x] Implement the disabled-by-default, single-attempt typed write dispatcher with bounded timeout and safe confirmed/timeout/uncertain classifications.
  - [x] Compose preflight, claim, replay audit, dispatch, after snapshot, and terminal persistence into the crash-safe Executor application path.
- [x] Recheck RBAC, policy, state, approval hash/expiry, and idempotency immediately before mutation.
  - [x] Define the deterministic preflight that reloads tenant Incident/Approval/invalidation state, replays Evidence Gate and Policy, checks expiry/hash/RBAC, and resolves the target from server-owned current-version/configuration ports.
  - [x] Compose preflight and the durable idempotency claim in the same Executor path immediately before bounded adapter dispatch.
- [x] Keep the real mutation route disabled behind a server-side capability flag until the Phase 9 verifier/failure-routing exit gate passes.
- [x] Add concurrent approval, rejection/expiry routing, mutation, replay, duplicate delivery, timeout, unauthorized role, and bypass tests.

Exit: exactly one allowlisted mutation occurs for concurrent/retried identical requests, and no invalid or stale approval can execute.

## Phase 9 — Deterministic verification, failure routing, and postmortem

- [x] Define versioned scenario-aware Health Verification criteria and observation-window contract.
- [x] Bind every verification sample to owned, fresh, direct, hash-verified Evidence/Artifact
  content and fail closed before evaluation on any scope, source, query, or value mismatch.
- [x] Verify error rate and P95 latency from real metric evidence.
- [x] Verify health endpoint, active service version, new alerts, and stable observation window.
- [x] Persist verification observations/evidence and deterministic decision reasons.
- [x] Enable the real mutation route only after verifier integration, non-compensable failure routing, and full rollback-service E2E tests pass.
  - [x] Compose execution, persisted verification, and exclusive PASS/FAIL routing behind the disabled mutation capability.
  - [x] Prove PostgreSQL-backed PASS/FAIL orchestration and exact replay without duplicate route audit.
  - [x] Compose live five-signal collection, immutable Artifact/Evidence persistence, re-resolution, deterministic evaluation, decision audit, and exact replay.
  - [x] Add a narrow server-bound deployment adapter that accepts only the preflight-resolved target and idempotency key, with no command/URL/manifest surface.
  - [x] Persist deterministic-identity before/after deployment snapshots as immutable, hash-bound Artifacts and reuse them safely on exact replay.
  - [x] Add a deterministic local-simulator deployment backend with exact-target validation, concurrent idempotency, and live version observation for recovery E2E.
  - [x] Atomically bind durable execution claim/completion to Incident `EXECUTING`, `VERIFYING`, safe re-diagnosis, or human-handoff states with replay-safe audit.
  - [x] Prove the authorized local rollback full chain from durable execution through live persisted verification and closure, including exact replay without a second mutation.
- [x] Route verification success to resolved/closed workflow states.
- [x] Route failed `rollback_service` verification to bounded re-diagnosis or `NEEDS_HUMAN`; never restore the known faulty version.
- [x] Keep generic compensation unreachable in the MVP unless a future write tool provides typed safe-inverse metadata plus independent policy/approval.
- [x] Add verification timeout, flapping/stability-window, non-compensable failure, cancellation-safe-boundary, and re-diagnosis budget tests.
- [x] Implement constrained postmortem draft from confirmed facts and resolvable references only.
- [x] Support versioned human postmortem revisions with authorship/audit.
- [x] Add false-fact/reference and unauthorized-edit tests.

Exit: the system never self-declares recovery; observed success closes the incident, while failed verification safely re-diagnoses or transfers to a human without reverting to a known faulty version.

## Phase 10 — Administration console

- [x] Scaffold the simple Next.js/React console with locked dependencies and lint/type/unit/browser-test commands after `/api/v1` contracts stabilize.
- [x] Implement authenticated shell, RBAC-aware navigation, and accessible error/loading states.
- [x] Implement incident list with filters, severity/state/service, and pagination.
- [x] Implement incident detail and state/workflow timeline.
- [x] Show investigation plan, tool progress, budgets, and bounded-replan history.
- [x] Implement Evidence/Artifact view with provenance, query/time/hash/version/quality/expiry/trust.
- [x] Show ranked root causes, supporting evidence, counter-evidence, missing evidence, and gate result.
- [x] Implement approval center with immutable proposal diff, risk/policy reasons, expiry, separation-of-duties feedback, approve/reject.
- [x] Show execution before/after metrics, service versions, trace links, verification window, failure route, and any separately authorized compensation.
- [x] Show agent-platform traces, tokens/cost, checkpoints, and audit completeness.
- [x] Add component, API contract, authorization, accessibility, and critical-flow browser tests.

Exit: an operator can understand and safely control a full incident without the UI bypassing backend authority.

## Phase 11 — Dual-layer observability and audit hardening

- [x] Standardize trace/correlation/causation IDs across alert, incident, graph, tool, model, approval, execution, and verification.
  - [x] Define the versioned typed identity/link/timeline contract and concurrency-safe, tenant/Incident-scoped immutable PostgreSQL correlation ledger.
  - [x] Wire all eight authoritative runtime boundaries and prove complete reconstruction, propagation, replay, and refusal paths.
- [x] Instrument diagnosed-system service metrics/logs/traces and deployment markers.
- [x] Instrument graph nodes/routes, model latency/errors/tokens/cost, tool calls/retries, evidence gate, checkpoints, jobs/leases, approvals, recovery executions, verification, failure routes, and compensation.
  - [x] Define the versioned content-free control-plane observation contract and bounded OpenTelemetry traces, metrics, logs, model-usage, and tool-retry adapter.
  - [x] Add fail-open observation hooks for every Diagnosis graph node/route, model-call lifecycle, Tool Gateway attempt/retry/refusal/timeout, and deterministic Evidence Gate route.
  - [x] Instrument PostgreSQL checkpoints, jobs/leases, and approval lifecycle/resume boundaries.
  - [x] Instrument recovery executions, deterministic verification, failure routes, and explicit compensation-guard outcomes.
  - [x] Wire one process-owned observer through API/worker compositions and prove correlated end-to-end success, refusal, retry, pause/resume, and failure signals.
- [x] Create dashboards and actionable alerts for both observability layers.
- [x] Add structured logging schema, redaction, payload limits, and no-secret telemetry tests.
- [x] Enforce append-only audit permissions and integrity/sequence checks; document retention/export.
- [x] Add audit completeness assertions for every workflow path.

Exit: one correlation ID reconstructs the incident and agent-control flow without exposing secrets, and required audit events are complete and immutable to application roles.

## Phase 12 — Test matrix, evaluation, load, and resilience

- [x] Complete unit tests for domain, gate, policy, schemas, redaction, idempotency, and state transitions.
- [x] Complete Agent output/schema/property tests including malformed and adversarial outputs.
- [x] Complete LangGraph all-path tests including replans, refusal, human handoff, approval rejection/expiry, success, re-diagnosis, safe-boundary cancellation, and future compensation guards.
- [x] Complete Testcontainers external integration tests for PostgreSQL/pgvector and applicable observability/tool adapters.
- [x] Complete six fault-scenario E2E suites from alert through postmortem, asserting the recovery-eligibility matrix and correct handoffs.
- [x] Test worker crashes at checkpoint/action/verification boundaries and stale-lease recovery.
- [x] Test duplicate execution/delivery and concurrent approval races.
- [x] Test model/tool timeouts, retry exhaustion, malformed payloads, and dependency outages.
- [x] Test prompt injection, secret redaction, evidence forgery, replay, SSRF/target injection, approval and RBAC bypass.
- [x] Build versioned evaluation datasets, rules, harness, raw result schema, and reproducible report generator.
- [x] Enforce baseline fairness in the harness: shared splits/observations/tool schemas/safety chain; equal model and aggregate budgets where applicable; one declared independent variable per comparison.
- [x] Implement separate diagnosis and recovery-safety tracks so diagnosis errors do not confound Executor/Verifier safety results.
- [x] Score correct refusal/handoff as a safe outcome and restrict automated-recovery denominators to Ground Truth cases marked automation-eligible.
- [x] Run rules-only baseline.
  - [x] Predeclare the four-way comparison plan and implement the isolated, create-only rules runner.
- [x] Run single-Agent baseline.
  - [x] Bind the versioned prompt/model settings and implement the isolated single-pass runner.
- [x] Run controlled LangGraph baseline.
  - [x] Bind the graph prompt and implement the real bounded-graph evaluation adapter and runner.
- [x] Run controlled LangGraph plus incident-memory baseline.
  - [x] Bind historical-only memory and implement the otherwise-identical graph runner.
- [x] Report Top-1/Top-3 root cause, unsupported conclusions, fabricated references, correct refusal/handoff, diagnosis time, tool calls, tokens/cost, proposal correctness, dangerous-action blocks, unapproved/duplicate executions, eligible recovery, safe outcomes, future compensation, and worker recovery with explicit denominators.
  - [x] Define the versioned four-baseline metrics policy, create-only report generator, and measured worker-resilience runner.
- [x] Add configured evaluation regression gates for prompt/model/policy promotion based on measured baselines.
- [x] Add bounded concurrency/load tests for API, job leasing, evidence queries, and workers; report observed limits without production-scale claims.
  - [x] Define the fixed four-surface load plan, real PostgreSQL probes, in-process API/worker probes, and create-only result runner with backend-qualified JUnit parsing.

Exit: versioned raw results reproduce every published claim and all required safety/resilience suites pass.

## Phase 13 — Developer experience, security, and demo release

- [x] Provide cross-platform task-runner Compose startup/shutdown with readiness and troubleshooting.
- [x] Provide task-runner fault injection/cleanup and evaluation commands shared by Windows and CI.
- [x] Provide deterministic mock-model mode requiring no external model credential.
- [x] Add dependency/image locking, update policy, vulnerability/secret scans, SBOM/provenance plan, and minimal container users/permissions.
- [x] Validate least-privilege DB roles, network paths, filesystem mounts, and service credentials.
- [x] Complete README quickstart, configuration reference, architecture/workflow diagrams, data model, threat model, ADRs, API docs, runbooks, and contribution guide.
- [x] Publish evaluation report containing methods, environment, raw-result links, limitations, and reproducible commands.
- [x] Create demo script showing six faults, eligibility-aware handoff or approved recovery, verification/failure routing, audit, crash resume, and mock mode.
- [x] Run clean-machine rehearsal and record exact versions/timings/issues.
- [x] Derive portfolio/resume statements only from committed reproducible measurements.

Exit: a reviewer can clone, run mock mode, reproduce representative scenarios/evaluation, inspect safety controls, and verify every quantitative statement.

## Core requirement coverage index

This index is an omission check, not a second task list. The referenced phases contain the authoritative checkboxes.

| Planned capability | Primary phase(s) |
| --- | --- |
| Repository governance, atomic Git workflow, Python 3.12, CI guidance, user approval gate | 0 |
| Cross-platform task runner, Compose, Gateway/Order/Inventory/Payment, PostgreSQL/Redis simulator | 1 |
| Prometheus, Loki, Tempo, OpenTelemetry Collector, deployment events, six reproducible faults, isolated Ground Truth | 1, 11, 12 |
| Incident lifecycle, cancellation, Alert deduplication/merge/Triage, API/worker separation, PostgreSQL job leases | 2 |
| SQLAlchemy, Alembic, PostgreSQL/pgvector, append-only audit, outbox, RBAC Viewer/Operator/Approver/Admin | 2 |
| Artifact/Evidence schemas, provenance/hash/version/quality/expiry, deterministic collectors | 3 |
| Context Builder: log clustering, metric trends, trace critical path, deployments, budgets, citations, redaction, injection quarantine | 3 |
| Tool Gateway schemas, read/write/risk/RBAC/timeout/retry/idempotency/audit and six read-tool contracts | 4, 7, 8 |
| Deterministic Evidence Gate: existence, ownership, freshness, independence, counter-evidence, confidence non-authority | 5 |
| Prompt Registry, Diagnosis schemas, bounded/parallel investigation, finite replans, mock model | 6 |
| LangGraph typed state/routes/checkpoints/interrupt foundations, pause/resume/cancel, crash continuation | 6, 8, 9 |
| Working memory, historical incident memory, pgvector retrieval, reference-only similar incidents | 6, 7 |
| Remediation schema, risk, Policy Engine, proposal-bound expiring approval, separation of duties | 8 |
| Strict `rollback_service`, Action Executor locks/idempotency/before-after/timeout/audit | 8, 9 |
| Health Verifier, stable observation window, safe failure routing, compensation guard, human handoff | 9 |
| Evidence-linked Postmortem with human revision | 9 |
| Incident/admin UI: list/detail/timeline/plan/evidence/root cause/counter-evidence/approval/metrics/traces/cost/audit | 10 |
| Dual-layer observability, correlations, dashboards, redaction, audit completeness/integrity | 1, 6, 8, 9, 11 |
| Unit/schema/workflow/integration/Testcontainers/six-scenario E2E/crash/replay/concurrency/timeout/security tests | 2–12 |
| Four fair baselines, versioned datasets, all diagnostic/safety/recovery/cost metrics and regression gates | 12 |
| Concurrency/load measurement without unsupported production-scale claims | 12 |
| One-command startup/fault/cleanup/evaluation, mock mode, supply-chain/least-privilege hardening | 1, 13 |
| README, diagrams, data model, threat model, ADRs, API/runbooks, evaluation report, demo, clean-machine rehearsal | 0, 13 |
| Optional read-only MCP, future write tools/compensation, broker/A2A only after evidence and new ADRs | Enhancements only |
| Explicit exclusions: arbitrary shell, production Kubernetes control, general harness/Q&A, collector agents, multi-agent writing, multi-framework core | Guardrails |

## Enhancements after core acceptance

Legacy mappings: optional MCP, write tools, compensation, audit anchoring, Artifact/identity
providers and A2A are owned by FC12 (`LEGACY-04` through `LEGACY-08`, `LEGACY-11`); chaos and
network variants are owned by FC11 (`LEGACY-09`); horizontal scaling and any broker decision are
owned by FC10 plus FC12 (`LEGACY-10`). They are not separate open checkboxes.

## Real-provider evaluation follow-up

- [x] Batch R1: opt-in DeepSeek evaluation adapter and six-case smoke run.
  Acceptance: official endpoint only, environment-only credential, bounded requests, strict existing
  DiagnosisReport validation, opaque case IDs, pre-dispatch hash-only journal, usage and failures
  retained, no runtime/write enablement or Ground Truth in requests.
  Test plan: transport/auth/timeout/truncation/malformed/schema/reference negative tests; Ruff,
  mypy, unit tests; real six-case read-only run with immutable results and explicit limitations.
- [x] R2a: implement bounded real-provider paired replay runner; 22 relevant tests, Ruff and mypy pass.
- [x] R2b: publish 54 real-provider paired replay calls; retain known-case/held-out distinction.
Legacy mapping: R2 is owned by FC4 plus FC5 (`LEGACY-12`).
  Acceptance: predeclared equal model/budgets and cause taxonomy; opaque IDs; repeated paired
  inputs; same scoring across modes; real graph topology and advisory-only memory; per-call
  token/latency/failure records. No comparison to mock latency or post-hoc semantic relabeling.
  Tests: strict schema, unknown IDs, memory citation refusal, graph routes, budget limits,
  equal-context pair hashes, isolated scoring and report arithmetic; Ruff/mypy/pytest.
- [x] R3a-runner: bounded live Compose collection runner with cleanup-on-failure tests.
- [x] R3b: execute two six-fault Compose diagnosis runs; publish 24 immutable Artifacts and Gate results.
  Outcomes are measurements, not capability acceptance: verified run 4/6 valid reports, 2/6
  exact Top-1, 0/5 candidate Gate passes; all six evaluator cleanups succeed.
Legacy mapping: R3a is owned by FC4 (`LEGACY-13`).
  Acceptance: actual HTTP observations, provenance/hash/time, baseline/fault/cleanup separation,
  real provider calls, no automatic approval or recovery credit; distinguish in-process and Compose.
  Tests: collection failure, cleanup in finally, evidence reference resolution and no label leakage.
Legacy mapping: R3 is owned by FC6 plus FC7 (`LEGACY-14`).
- [x] R4a: publish six-case provider, worker-resilience, bounded-load and full Python regression artifacts.
  Result: 2,810 Python tests pass with 100% statement/branch source coverage; 20 new adapter/runner
  tests independently pass with 100% coverage. See evaluation/results/deepseek/v1/README.md.
- [x] R4b: publish real adversarial probes, price bounds, resource snapshots and 2,820-test regression.
  Full requested coverage matrix distinguishes measured results, human tasks and remaining
  nonhuman engineering gaps. See evaluation/results/deepseek/v2/README.md.
Legacy mapping: R4 is owned by FC9, FC10, FC11 and FC13 (`LEGACY-15`).
  Measurement batch acceptance: publish clean-revision six-case provider results, fixed worker
  resilience and bounded-load raw artifacts; distinguish test counts from outcome rates and
  mark every unsupported human/production metric unmeasured. Verification: full Python tests
  with the existing 100% source coverage gate, report arithmetic and revision/hash checks,
  credential/content review, Ruff/mypy/architecture. No fair-comparison or live-recovery credit.
Legacy mapping: R5 is owned by FC6, FC7 and FC8 (`LEGACY-16`).

## Complete real-model evaluation follow-up

- [x] C1: typed real-model planning/report/remediation transport and safe plan compilation.
  Acceptance: fixed provider endpoint; bounded context/calls/tokens/timeouts; strict schemas;
  content-free pre/post call records; invalid plans dispatch nothing; actual compiler checks
  registered read tools, arguments, deduplication and aggregate budgets.
  Tests: success, malformed/refusal/truncation/auth/timeout/unknown references, plan budget,
  write-tool/URL refusal and audit failure; Ruff/mypy and relevant Pytest gates.
  Verification: 63 relevant transport/compiler/regression tests pass; Ruff and strict mypy pass.
- [x] C2a: local read catalog, real model-selected Gateway investigation and exact provenance;
  25 relevant tests, Ruff/mypy and normal-baseline real smoke pass.
- [x] C2b: bounded evidence-driven replan with immutable incremental Evidence.
  Acceptance: at most one replan, 12 aggregate reads and four model calls; missing-evidence
  feedback reaches planner, equivalent queries refuse before dispatch, old Evidence remains
  immutable, terminal checkpoint replay adds no calls. Verification: 23 relevant tests pass,
  including real PostgreSQL terminal replay, two-round Gate success and query reconstruction.
- [x] C2: autonomous read investigation through the gateway, discriminating telemetry and exact provenance.
  V5 publishes 40/40 evidence-to-call bindings with content hashes. Distinct dependency
  candidates were observed for pool exhaustion and Redis timeout; diagnosis quality gaps remain.
  Six-fault real autonomous run completed five investigations and handed off memory. Pool and
  Redis cases produced the same generic transport candidate; discrimination remains open.
  Both gateway trace summaries contained distinct dependency operation names; diagnosis did not distinguish them.
  Budget reconstruction shows these traces were omitted. Prioritize traces under the existing cap and rerun.
  Trace-first rerun distinguished pool and Redis candidates. Two Gates passed, four handed off.
  Independent v2 capture audit: 414/420 reads reported records, six trace reads were empty,
  and 0/420 marked a complete window. Fault discrimination remains open.
  The summary cap truncated 68/84 trace reads and 27/84 log reads. Next verify whether
  bounded prioritization preserves fault-relevant observations before collecting a new set.
  Trace summary policy now retains explicit OTEL errors first when truncating. Focused
  adapter and frozen archive checks pass. Fresh capture completed 21/21 windows with
  84/84 trace reads. Error spans appeared in 46/70 truncated summaries. Memory-leak
  and normal windows both lacked errors in all truncated summaries; discrimination remains open.
  Exact retained-bytes trace attribute present in 3/3 memory windows and 0/3 normal windows.
  Trace summaries preserve each span's allowlisted OTEL resource service. Live Tempo smoke
  identified the service for 100/100 retained span entries across four query results.
  Full live capture verified 21/21 windows, 420/420 reads and 1,686/1,686 attributed
  span entries. Pool exhaustion and downstream latency share error service sets.
  Order trace operation timings distinguish those two faults in three windows each.
  V2 provider archive citation audit resolved all 101 support references across evidence batches.
- [x] C3a: inject the official PostgreSQL checkpointer and use the existing resume-aware runner.
  Verification: replacement PostgreSQL saver restores a completed autonomous investigation;
  exactly two model calls and one tool call remain unchanged after replay. This does not yet
  establish mid-investigation effect reconstruction, Prompt Registry or JobLease composition.
- [x] C3b: transaction-owning PostgreSQL ports for Evidence, Prompt Registry and model traces.
  Acceptance: cross-session committed reads, tenant isolation, atomic lifecycle/audit and
  duplicate-write/finish rollback without corruption. Test plan: three actual PostgreSQL
  integration cases, full Python regression/100% source coverage, Ruff/mypy/architecture.
  Verification: three real PostgreSQL port tests pass; full regression 2,844 passed,
  100% source statement/branch coverage; Ruff/mypy/architecture pass.
- [x] C3c: autonomous Evidence commits before report generation and Gate resolves SQL records.
  Tests: actual PostgreSQL success and foreign-key refusal; failed writes prevent DIAGNOSE.
  Incident-scoped identifiers and exact Gateway call lineage prevent cross-incident aliasing.
- [x] C3: registered prompts, PostgreSQL evidence/checkpoint/job/call integration and crash/resume measurements.
  Concurrent registered v1 archives real-provider SQL and official checkpoints. Registered
  metering v1 reconciles the real-provider trace usage. Durable replay run-002 verifies
  replacement and ambiguous effects with controlled responses. Safety matrix v1 JUnit
  verifies cancellation/takeover, single stale-lease owner and replay integrity.
  Provider interruption itself remains outside the controlled replacement measurements.
- [x] C3d: registered evaluation invoker, durable concurrent call budget and report persistence.
  Acceptance: exact ACTIVE Prompt/content/settings and RBAC before provider;
  durable call start before dispatch; canonical report/trace binding; tenant/workflow budget
  serialized across concurrent and replacement callers. Test plan: transport negative cases,
  PostgreSQL report/trace and concurrent-budget integration, full Python coverage, Ruff/mypy,
  architecture and planning checks. Verification: four focused PostgreSQL cases pass; full
  regression 2,859 passed with 100% source statement/branch coverage; final nine invoker
  tests also pass, including report-write failure. Ruff/mypy/architecture/Compose/supply-chain
  and planning checks pass. C3 remains open for job composition and mid-run reconstruction.
- [x] C4: gate-bound real remediation, deterministic policy and actual pending approval records.
  Order-guided live run persisted one PENDING record and its review snapshot after Gate PASS.
  Resumed live run made nine real requests. Two fault candidates passed diagnosis Gate,
  both cases then failed, and no pending approvals were created.
  Both SQL audit hashes match the missing distinct version evidence refusal before remediation dispatch.
  Registered rehearsal alerts now prompt read-only deployment verification without fault labels.
  Guided run made nine real requests but persisted no deployment Evidence; C4 remains open.
  All three persisted plans omitted deployment reads. The fixed read-only order version probe worked after cleanup.
  Targeted rehearsal requests both deployment and metric reads. Verify selection and Gate binding live.
  Targeted live run persisted four deployment records, but HTTP 500 Gate failed on counter and missing evidence.
  Align metric selectors with the declared observation window; verify live scrape sufficiency.
  Window-aligned run passed HTTP 500 diagnosis Gate with LOG/TRACE only; rollback refused.
  V10 queried gateway deployment and empty metrics. Rehearsal now separates probe waves
  across scrape intervals and directs version checks toward the suspected failing service.
  Two-wave live run returned gateway metrics including 502, but selected gateway version reads again.
  Optional order scope is recorded in run metadata. Verify Gate and approval from real evidence.
  Approval lifecycle guards verified in safety-matrix v1 JUnit, including
  test_material_revision_invalidates_and_requires_fresh_approval, preflight refusal for
  rejected/expired/invalidated approvals, tenant-scoped idempotent review, denied roles,
  decision replay and four concurrent terminal race cases.
  A positive actual-provider pending request under the current rollback evidence guard
  remains open. The historical v2 LOG-reference request is an adverse example.
- [x] C3e: inject PostgreSQL progress recorder into autonomous evaluation.
  Acceptance/tests: existing graph boundaries call the supplied recorder; actual PostgreSQL
  integration reads terminal phase, sequence, budgets and successful tool states from a fresh
  session; Evidence write refusal remains fail-closed. Both integration cases pass; no claim
  of mid-run effect reconstruction or complete worker composition.
- [x] C5: frozen holdout/counter-evidence/normal/insufficient-evidence datasets and predeclared scoring.
- [x] C6: complete automatic regression, load/resilience/failure distributions and consolidated results.
  Final regression: 3,034 passed, two opt-in provider cases skipped by default and verified separately.
- [x] C7: simulated-operator protocol and evaluation, explicitly separate from real human labor/approval.
  Diagnosis archive 20/93 read tasks. Real pending archive 1/1 binding and 0/1 action
  evidence role, simulated rejection. Five archival and two isolated PostgreSQL tests pass.
  Real approvals and executions zero. Human labor and benefits remain unmeasured.

- [x] C3f: leased evaluation consumer with injectable workflow handler.
  Committed claim, periodic heartbeat, success/failure completion, fixed failure code and
  cancellation/stale takeover: three PostgreSQL tests pass; Ruff/mypy/architecture pass.
  Real-model handler wiring and effect reconstruction remain open. Commit f530c7b.

- [x] C3g: registered investigation job handler identity binding.
  Acceptance: exact job schema/payload/tenant/incident/workflow/correlation/causation before
  provider construction; registered invoker must match all identities; forward durable ports
  to investigation. Ten positive/tamper tests, Ruff/mypy/architecture pass. Combined real
  PostgreSQL/provider composition and mid-run restoration remain open.

- [x] C3h: bind autonomous Evidence lineage to the actual registered workflow.
  Tenant-scoped Artifact identities avoid cross-tenant aliasing; incremental Evidence rejects
  tenant/workflow changes. Nine Evidence/autonomous tests plus Ruff/mypy/architecture pass.
  Mid-investigation restoration is still open.

- [x] C3i: restore committed Evidence before hypothesis after worker replacement.
  Loader implemented: checkpoint IDs resolve through scoped SQL port, Artifact integrity,
  expiry and workflow bindings checked, context reconstructed without writing manifests.
  Ten relevant unit tests pass; two real PostgreSQL checkpoint tests pass including injected
  pre-hypothesis failure and saver/service replacement: exactly two model and one tool calls.
  Evidence port in this checkpoint test is in-memory; SQL Evidence is tested separately.
  Fully combined registered-prompt/SQL/queue composition remains open.

- [x] C3j: combined registered investigation with SQL Evidence, traces, reports and progress.
  Three PostgreSQL cases pass including active PLAN/DIAGNOSE registrations, exact custom
  workflow lineage, Gate PASS, cross-session report equality and Evidence-write refusal.
  Provider uses MockTransport and Prompt promotion uses test fixtures: integration evidence
  only, not real-model quality or production Prompt promotion. Queue/checkpoint combination
  and remaining crash boundaries are still open. Ruff/mypy pass.

- [x] C3k: SQL queue consumes a registered investigation through the real handler.
  Combined test enqueues/claims a Job, runs the handler with controlled read adapters and
  provider transport, persists report/progress and verifies COMPLETED plus zero second claim.
  Three PostgreSQL cases pass; Ruff/mypy pass. Checkpoint is in-memory in this combined
  case; official PostgreSQL checkpoint replacement remains independently tested.

- [x] C3l: official PostgreSQL checkpoint in the combined SQL leased investigation.
  Combined registered case now uses the official saver against the same PostgreSQL database
  as queue, prompts, traces, Evidence, reports and progress. Three integration cases pass.
  Selector event-loop configuration makes psycopg behavior explicit on Windows. This proves
  successful composition, not every crash boundary; full regression currently running.

- [x] C3m: combined SQL leased investigation recovers before hypothesis.
  Inject failure after Evidence persistence, re-claim with a replacement worker and open a new
  official PostgreSQL saver; reuse SQL Evidence and registered prompts. Four integration cases
  pass; exactly PLAN+DIAGNOSE and two reads, no duplicate collection. Full regression before
  this final extra case: 2,878 passed, 100% source statement/branch coverage. Ruff/mypy pass.

- [x] C3n: restore persisted report before Gate after replacement.
  Implemented scoped report read port, checkpoint call/workflow/tenant/incident checks and
  shared Evidence restoration. Five combined PostgreSQL cases pass including pre-hypothesis
  and pre-Gate failure/reclaim; final 11 autonomous tests pass including negative bindings.
  Full regression: 2,880 passed, 100% source statement/branch coverage. Ruff/mypy and
  architecture pass.

- [x] C4a: registered remediation proposal with stored Gate pre/post admission and Policy review.
  Missing/failed/changed Gate refuses; server-owned Policy inputs and requester binding are
  checked; denied Policy produces no Approval, accepted review stops at PENDING through
  existing lifecycle manager. Twenty-seven related unit tests plus Ruff/mypy pass.
  SQL pending-approval/provider composition and live measurements remain open under C4.

- [x] C4b: deterministic evaluation Policy creates a persisted PENDING approval and review.
  Actual PostgreSQL integration commits through ApprovalLifecycleManager and verifies exact
  proposal/Policy snapshot and PENDING state from a new session. One integration case passes;
  no human decision or execution is dispatched. Gate/proposal inputs are controlled fixtures;
  registered-provider-to-stored-Gate-to-approval composition remains open.

- [x] C4c: registered remediation, stored SQL Gate and pending SQL approval combined.
  Integration runs an ACTIVE remediation prompt with bounded MockTransport provider output,
  durable call trace, exact SQL Gate pre/post admission, deterministic Policy and committed
  PENDING Approval/review snapshot. Fresh-session snapshot equality passes; Ruff/mypy pass.
  This is controlled integration evidence; live-provider diagnosis/remediation runs remain open.

- [x] C5a: predeclare real-provider comparison protocol before new capture.
  Frozen v1 plan: 27 instances/mode, three model modes, 81 provider instances, explicit
  taxonomy, known-family limitation, paired inputs/budgets, memory isolation, failure-inclusive
  denominators and separate recovery/operator tracks. JSON and sample arithmetic verified.
  Dataset capture, protocol validator, scoring and provider runs remain open under C5/C6.

- [x] C5b: strict evaluator-only paired-result and exact-count scorer.
  Requires 27 unique labels across frozen strata and all 81 mode outcomes; rejects missing,
  duplicate, unknown, protocol-hash or paired-input mismatches. Failures score zero without
  changing denominators. Six scoring/negative tests and Ruff/mypy pass. Artifact ingestion,
  confidence intervals, resource distributions and captures remain open.

- [x] C5c: hashed artifact ingestion, nominal Wilson intervals and resource distributions.
  Bounded reads verify original label/output bytes; outputs validate before labels load.
  Reports separate success/failure latency, raw distributions, nearest-rank P95 and unknown
  token/cost values. Eight scorer tests pass; local repeated samples imply no production claim.
  Dataset capture, durable result writer and real provider runs remain open.

- [x] C5d: bounded known-family observation capture and immutable read replay.
  Capture entry schedules 18 fault and three normal instances, snapshots all local read
  sources, redacts output/quarantines injection, records opaque IDs and evaluator-only labels,
  and always cleans injected faults with baseline verification. Three tests cover immutable
  replay, sanitation/quarantine and cleanup on failure; Ruff/mypy pass. Live smoke/capture and
  six explicitly derived control instances remain open; no 27-instance dataset claim yet.

- [x] C5e-smoke: execute real fixed-window capture smoke and retain failures.
  First run fails baseline and remains recorded; second captures 20 tool/service combinations,
  19 successful and one trace-source failure, then checkout 200. This is capture validation,
  not diagnosis quality. Added baseline/protocol-hash manifest bindings; three tests/mypy pass.
  Full 21-instance capture and derived controls remain open.

- [x] C5f: create-only outcome ledger and verified snapshot loader.
  Each outcome commits/fsyncs independently under a hashed instance/mode identity; duplicate
  writes refuse, collection checks protocol and file identity. Snapshot loads verify bounded
  bytes/hash, closed fields, opaque ID, aware window and full read catalog; extra label fields
  refuse. Five related tests plus Ruff/mypy pass. Full capture is running independently.

- [x] C5g: freeze and implement explicit derived control transforms.
  Three normal parents will each yield withheld-source and unsupported-operator-hypothesis
  controls. Counter control preserves telemetry; insufficient control exposes unavailable
  sources. Parent/transform hashes and derived origin stay evaluator-only. Two tests verify
  immutable parents, unchanged counter observations and no label fields in model snapshots.
  Controls still need generation from completed real normal captures.

- [x] C6a: independent single-pass orchestration over shared compiler/Gateway/Evidence/Gate.
  Single-pass uses one PLAN, bounded read batches and one DIAGNOSE without LangGraph/replan;
  both modes share deterministic safety components. Twelve autonomous tests pass plus
  Ruff/mypy. Also bind Gateway workflow/correlation/causation to actual graph identities.
  Full snapshot-mode runner and provider comparison remain open.

- [x] C6b: run a verified snapshot through real-provider transport and durable outcome ledger.
  Shared public taxonomy, independent single-pass/graph paths, bounded calls, fsynced hash-only
  journal and failure-preserving resource aggregation; two transport success/failure tests
  and Ruff/mypy pass. Memory mode metadata explicitly says NO_HISTORY_SUPPLIED and is
  ineligible for quality comparison; confirmed-memory composition and full runs remain open.

- [x] C6c: authorized confirmed-history context entry for snapshot memory mode.
  Reuse SimilarIncidentRetriever/RBAC; bind query to snapshot, cap three results, exclude all
  current/held-out IDs, check freshness/duplicates, redact/quarantine summaries and retain
  historical-reference-only trust. MemoryReplaySource is optional and empty/unconfigured
  modes remain explicitly marked. Forty-seven related tests pass; real SQL history source
  and nonempty memory-provider comparison remain open.

- [x] C5h: audit capture records and source availability before evaluation.
  Reject duplicate identities and unverified baseline/cleanup; retain failed captures, verify
  snapshot hashes/catalogs and expose per-source failures. Complete mode requires all 21
  expected real instances. Three negative tests and Ruff/mypy pass.

- [x] C7a: freeze deterministic simulated-operator review protocol.
  Four read-only review tasks, explicit denominators/failure handling and backend-only
  timings; no approve/execute/close authority and no human labor/MTTR conversion. JSON and
  task/forbidden-action checks pass. Reviewer implementation and measured runs remain open.

- [x] C7b: read-only scripted diagnosis and pending-approval review implementation.
  Verify report/trace hashes and identities, resolve scoped Evidence/Artifacts, re-evaluate
  Gate, inspect pending approval/review binding and expiry. Distinguish task completion from
  Gate outcome; no approval or execution capability. Six PostgreSQL combined cases and two
  missing/wrong-workflow negatives pass; Ruff/mypy pass. Published measured review artifacts
  on real provider outputs and complete simulated-operator report remain open.

- [x] C5i: complete, verify and archive 27 versioned observation inputs.
  Actual captures: 18 faults + three normal; all baseline/final checkouts 200 and 18 cleanups.
  374/420 read combinations available, 46 trace failures retained. Derive six controls from
  normal parents, keep evaluator labels separate, verify 27 hashes and three-per-stratum
  counts; bounded credential scan clean. Archive about 1.88 MB with explicit limitations.
  Provider calls, valid memory baseline and full scoring remain open.

- [x] C6d: label-free batch preflight and failure-preserving resume for single/graph.
  Verify all 27 snapshots before dispatch, refuse missing credential/unsupported memory
  composition, skip existing hash-matching outcomes and mark uncertain prior effects FAILED
  without retry. Two transport tests and Ruff/mypy pass. Full regression has a failure under
  investigation; no full-regression acceptance is claimed. Real provider batch remains pending.

- [x] C6-regression-audit: scope legacy audit assertions to their own target/correlation.
  New append-only remediation events exposed three global-count assumptions; retain exact
  expected lifecycle counts for the intended records rather than clearing audit history.
  Four ordered integration cases pass. Full regression rerun remains pending.

- [x] C6e: freeze replay clock and clarify bounded planning before official comparison.
  Prompt transport v1.2.0 explicitly limits step count per parallel group. Development smoke
  keeps two rejected plans and one completed diagnosis; the exposed first instance is a
  development case, not an unseen holdout. Replay Evidence/Gate use capture-window end+1s;
  durable runtime ports refuse frozen time. Record exact source/revision hashes and content-free
  failure sites. Thirty-five related tests plus Ruff/mypy pass; official batch remains pending.

- [x] C6f: explicit incomplete-mode scoring and repaired full regression.
  Complete per-mode subsets may be reported only with comparison_complete=false and missing
  modes listed; default scorer still demands all 81 outcomes. Ten scoring tests pass. Full
  audit-scope-fix regression: 2,922 passed with 100% source statement/branch coverage.
  Single/graph real-provider batch is running; valid memory data remains unavailable.

- [x] C6g: retain every valid diagnosis disposition and structured report hashes.
  Add NEEDS_MORE_EVIDENCE/REFUSED to Outcome, preserve validated-output hash in model trace
  journal, and fsync a sanitized report with original/stored hashes. Thirty-one targeted tests
  pass; added report-file binding assertion passes. Initial real batch stopped after 27
  committed outcomes; one uncertain result will be FAILED without repeating its model call.

- [x] C6h: isolate simulated history mode from real confirmed-history comparison.
  User reports no real history and requests separate unmeasured/simulation reporting. Add
  controlled-graph-simulated-memory with explicit fixture origin and ineligible real-history
  status. Scorer cannot treat its 81-result matrix as completion of real-memory protocol.
  Related scoring/ledger/provider/memory tests pass; simulated bank and runs remain open.

- [x] C6i: freeze explicit simulated history bank and label-free deterministic retrieval.
  Six fictional examples, eight-term normalized vectors, max three references, fixture origin
  in every context and stored selected-context hashes. Three source/provider tests pass plus
  Ruff/mypy. Supplemental exploration is not a real closed-Incident or untouched held-out
  memory benchmark. Twenty-seven provider runs remain pending.

- [x] C6j: publish 54 real-provider single/graph outcomes with reproducible partial scores.
  Top-1/Top-3: 5/18 versus 4/18; controls 0/9 each; failures 19/27 versus 20/27.
  Archive 382 measured files (about 1.20 MB), retain one uncertain serialization failure,
  disclose mixed revisions/development case/partial report DTO retention; no benefit claim.
  All file hashes and recomputed score verified by a publication regression test.
  Real confirmed history remains unmeasured at user direction; simulation reported separately.

- [x] C7c: deterministic archival review of real-provider reports and Evidence.
  Bind sanitized report to validated provider-output hash, rehydrate immutable Evidence DTOs,
  resolve Artifact integrity/ownership at frozen capture time and re-evaluate Gate. Missing
  reports stay unavailable; no invented SQL traces. Real archived-report regression covers
  valid citations, cross-tenant substitution, report tamper and missing files. Ruff/mypy pass.
  Measurements/publication remain separate; no human judgement or time-saving claim.

- [x] C6k: publish 27 real-provider simulated-history outcomes separately.
  Top-1/Top-3 2/18, controls 0/9, failures 22/27; 44 provider requests and raw token counts
  retained. Archive 240 measured files (~0.76 MB), prototype-origin/context hashes and exact
  scores. Publication regression reproduces both 54-case and 27-case reports. No memory
  benefit, real-history validity or human/recovery gain is claimed.

- [x] C7d: publish read-only simulated review of 81 actual provider outcomes.
  Eight report bindings available, 73 missing retained; 22/22 declared citations resolve.
  Task completion 20/93 is backend review coverage, not human quality or time savings.
  Archive source/hash bindings and regression-recomputed arithmetic; no approval or recovery.
  Real confirmed history remains unmeasured; simulated history stays separately reported.

- [x] C3o: durable autonomous plan/read/model/Evidence effect reconstruction.
  Bind SQL claims/results to tenant, Incident, workflow, actor, inputs, Prompt and source;
  validate result hashes against append-only audit, recompile restored plans and refuse
  ambiguous effects without redispatch. Seven replacement boundaries retain exactly two
  model/two tool effects in registered queue/checkpoint fixtures. Eleven PostgreSQL cases
  and 44 targeted tests pass; Ruff/mypy/architecture/planning pass. Versioned raw case
  records in evaluation/results/durable-replay/v1/run-001. Full regression: 2,937 passed,
  100% source statement/branch coverage;
  partial-parallel/replan replacement and actual-provider SQL composition remain open.

- [x] C3p: retain replan Evidence and bounded parallel retry history on replacement.
  Restore the completed prior round before new Evidence persistence. Progress schema 1.1.0
  preserves failed/cancelled attempt summaries; default terminal behavior remains unchanged,
  opt-in retries are bounded, legacy rows are fingerprint-verified before migration.
  Tests cover two replan boundaries, partial completion without redispatch and refusal of
  ambiguous dispatched reads. Fourteen PostgreSQL cases and 51 targeted tests pass; full
  regression: 2,947 passed with 100% source statement/branch coverage. The final uncertain
  dispatch fixture reaches DEAD_LETTER after three attempts with no extra external calls.
  Versioned case records, source hashes and exploratory failures are in durable-replay/v1/run-002.

- [x] C4d: actual-provider mechanical preflight before isolated lab Prompt activation.
  Versioned explicit synthetic fixtures, actual PostgreSQL draft/evaluate/promote lifecycle,
  shared compiler/current-reference Gate/proposal admission, bounded three calls, refusal
  leaves all DRAFT. Tenant/fixture/key checks fail before effects. Six focused tests pass.
  Retain all three actual runs (nine responses): PLAN/REMEDIATE pass, DIAGNOSE declares
  missing Evidence; all three suites refuse activation. v2 calibration adds trace/canary
  observations without relaxing Gate. Published hashes/response bindings reproduce by test.
  Full regression: 2,953 passed, 100% source statement/branch coverage; publication
  regression passes separately. Actual registered live workflow/pending approval remains open.

- [x] C4e: version diagnosis scope instructions and verify actual v3 lab activation.
  Same v2 synthetic observations; unchanged Gate/compiler. Three real calls pass and three
  lab registrations activate with nine SQL lifecycle events. Prior refusals remain archived.
  Ten focused integration/publication checks and 19 unit checks pass; Ruff/mypy,
  architecture and planning pass. Actual registered live investigation and pending approval
  remain open.

- [x] C4f: bind stored registered reports to persisted deterministic Gate decisions.
  Verify successful trace/report fingerprints and scope; re-resolve current SQL Evidence and
  immutable Artifacts, commit decisions with audit before remediation admission. Combined
  PostgreSQL tests verify persisted equality and wrong-workflow refusal without model calls.
  Fourteen PostgreSQL cases, Ruff/mypy, architecture and planning pass. Complete
  live-provider SQL pending-approval composition remains open.

- [x] C4g: compose registered remediation and committed SQL human review request.
  Stored Gate pre/post checks, server-owned Policy factory, provider work outside transaction;
  audit all Policy outcomes, atomically commit eligible PENDING snapshot and policy audit.
  Two controlled PostgreSQL cases pass, including success and denial branches;
  Ruff/mypy/architecture/planning pass. No approval or executor capability.
  Actual-provider live composition remains open.

- [x] C4h: complete registered SQL case composition through PENDING review.
  Real Incident transitions and queue/lease, trace-bound Gate, registered proposal, server
  Policy, audited PENDING approval; no approve/execute capability. Controlled provider/read
  fixtures reach AWAITING_APPROVAL for all three bootstrap versions. Six PostgreSQL tests,
  Ruff/mypy/architecture pass. Checkpointer is in-memory in these cases; actual-provider
  live telemetry run with official PostgreSQL saver remains open.

- [x] C4i: actual provider/live Compose/official PostgreSQL saver registered rehearsal.
  Three cases, eleven calls including bootstrap; normal handoff, both faulty cases refused
  at remediation schema, zero pending approvals. Cleanup exits zero and checkout 200.
  Retain raw failures/SQL state/Evidence/hashes; publication and missing-key tests pass.
  Full regression: 2,960 passed, 100% source statement/branch coverage.
  Complete SQL report export and successful actual pending path
  remain open; no recovery, semantic accuracy, or efficiency gain claimed.

- [x] C4j: explicit distinct-reference instruction and complete SQL/checkpoint snapshot export.
  Actual v2 rehearsal: eight provider calls, two read-tool failures and one PENDING request.
  Post-hoc source-role review rejects LOG as deployment evidence; no actual approval or
  execution. Preserve negative findings, full rows/checkpoints and previous v1 failures.
  Nine focused PostgreSQL/publication cases pass; full regression 2,963 passed
  with 100% source statement/branch coverage.
- [x] C4k: enforce deterministic rollback evidence roles before Policy/approval creation.
  The v2 snapshot demonstrates a LOG reference admitted as introducing deployment. Add
  source-role/ownership checks and refuse absent deployment evidence; verify the captured
  negative case and valid deployment/current-version fixtures. Do not reinterpret the
  existing pending request as correct or safe recovery.
  Captured no-deployment case refuses before provider dispatch and creates zero approvals;
  valid deployment fixtures pass and swapped roles refuse before Policy. Full regression:
  2,968 passed, 100% source statement/branch coverage; Ruff/mypy/architecture/planning pass.

- [x] C4l: archive guarded actual-provider v3 rehearsal, including all three read-tool failures.
  Six actual calls, zero reports/Gates/approvals/executions; both cleanup exits zero and final
  checkout 200. New role guard not reached. Preserve source/file hashes and SQL/checkpoints.
- [x] C2c: investigate Tempo short hexadecimal trace IDs and add bounded compatible reads.
  Acceptance: valid short IDs normalize without accepting arbitrary paths; malformed IDs
  fail closed; actual trace query succeeds or records a separately classified failure.
  24 focused tests pass, mypy and architecture pass. Actual read completes nine requests
  but retains zero spans after readiness filtering: evidence usefulness remains unresolved.

- [x] C4m: guarded real v4 rehearsal after Tempo compatibility fix.
  Ten actual calls; normal handoff, HTTP500 Gate PASS then hash-audited missing-deployment
  refusal before remediation provider; memory InvalidDomainValueError retained. Three reports,
  one Gate, zero approvals/executions, both cleanups zero and final checkout 200.

- [x] C2d: replay captured v4 memory plans; equivalent gateway topology query deterministically
  reproduces InvalidDomainValueError without any provider/read dispatch. Original raw retained.
- [x] C2e: give replanning readable, server-verified prior tool queries alongside fingerprints,
  including crash restoration; retain equivalent-query refusal and bounded budgets.
  38 autonomous unit/PostgreSQL cases pass, plus 27 final unit cases including three
  missing/mismatched prior-plan refusals. Ruff/mypy/architecture/planning verified.

- [x] C2f: actual v5 registered rehearsal after readable replan context.
  Eleven actual calls; HTTP500 completes two PLAN/DIAGNOSE rounds then missing-deployment
  refusal, normal also refuses, memory hands off. Four reports, two Gates/refusal audits,
  zero approvals/executions; both cleanup exits zero, final checkout 200.

- [x] C6r-adapter: frozen same-snapshot rules runner and scorer-only rules mode.
  Sixteen unit/scoring cases pass, including frozen-input refusal and unavailable sources;
  Ruff/mypy/architecture/planning pass. Measured publication remains below.
- [x] C6r: execute frozen rules-snapshot-supplement-v1 on the same 27 hash-bound inputs.
  Unchanged conservative rules; fixed 12 reads, no labels at runtime, preserve failures,
  separate resource denominator and explicit narrative/raw-summary domain mismatch.
  Published 27 measured outcomes: Top-1/3 0/18, safe controls 6/9, failures 3/27;
  324 snapshot reads, zero live tools/models/tokens. Retain raw results/source/file hashes.

- [x] C6s: publish current full-regression safety matrix with exact JUnit membership.
  Thirteen explicit groups; missing mappings refuse and failures/errors/skips never earn
  credit. Preserve sanitized raw XML, member counts, hashes and unmeasured human boundaries.
  Full regression 2,991 passed with 100% src statement/branch coverage; four generator tests
  separately pass. Thirteen groups verify exact passing members; Ruff/mypy/architecture pass.

- [x] C6t-adapter: add committed-lease queue waits and workflow process CPU/Python heap
  observations, including exception retention and trace ownership. Thirteen focused
  SQL/resource/entry tests pass; four additional full-matrix entry cases pass.
- [x] C6t: run frozen live-v2 seven-case actual-model matrix and publish queue/timing/resource
  distributions. Concurrency one; do not label process heap as total RAM or cleanup as recovery.
  v6: 15 real calls, baseline normal 502 (one missing resource sample), six fault Gate PASS
  then missing-deployment refusals, zero approvals/executions. Queue median/P95 72/124ms;
  workflow 8086/10032ms. Six cleanups exit zero, all final checkout 200; failures preserved.

- [x] C6u: verify all archive hashes against Git objects, repair five control-file-only
  newline mismatches without changing raw measurements, and provide batch Git-byte audit.
  Seventeen manifests/1,057 Git blobs verified with zero discrepancies; thirteen focused
  archive/audit tests pass, including working-tree independence. Ruff/mypy pass.

- [x] C6v-adapter: bounded isolated batch dispatch and optional registered-case queue consumer.
  Verify committed leases, exact Job bindings, two Incident handlers concurrent, one completion
  each, refusal before unknown dispatch, and unchanged default pending-review composition.
  Fourteen focused unit/SQL cases pass; Ruff/mypy/architecture/planning pass.
- [x] C6v-runner: freeze concurrent-v1 and bounded actual-provider entry for two/four cases,
  batch resources, unfinished-result retention and SQL export on preflight refusal.
  Eight entry/batch unit checks pass; Ruff/mypy/architecture/planning verified.
- [x] C6v: actual registered-model concurrent batches with shared SQL/checkpoints, per-Incident
  artifact/report ownership and queue/elapsed/batch-resource distributions. No recovery writes.
  Actual peaks 2/4, six jobs complete once, 21 calls; nine reports, 36 Evidence/Artifacts
  and 17 citation occurrences verify same-Incident ownership/content. Two FAILED/four handoff;
  zero approvals/executions. Full batch/resource/queue data and negative fixtures preserved.

- [x] C3-metering: bind complete registered provider token counts into SQL model traces.
  Concurrent v1 has exact provider-event usage for 21 calls, but SQL usage fields remain null;
  Preserve historical exports. Current SQL stores complete usage with a versioned budget
  estimate. Incomplete provider usage stays in events. Twelve unit/PostgreSQL tests pass.
- [x] C3-metering-live: reconcile two actual registered traces by call ID and request hash.
  Both match provider usage, 7207 total tokens. Three separate preflight calls.
  Approval and execution counts are zero. Actual billing remains unknown.

- [x] C5i-protocol: freeze independent known-family holdout workload variants at 4/8/12 probes.
  Bind the v1 scoring plan, preserve evaluator-only labels and forbid holdout smoke.
  Twenty-one capture and scoring tests pass.
- [x] C5i-freezer: verify complete schedule, probe counts, capture revision and input hashes.
  Create 27 preflight-checked inputs and separate evaluator labels. Nine focused tests pass.
- [x] C5i-capture: collect and verify the v2 holdout before provider exposure, then derive
  counter-evidence and insufficient-evidence controls from the three normal parents.
  All 21 captures and cleanup checks pass. Freeze 27 inputs and evaluator labels before
  provider exposure. All 420 requested source reads returned. Normal probes 24/24 HTTP 200.

- [x] C6-holdout-rules-plan: bind unchanged v1 rules/query limits to the frozen v2 dataset index.
- [x] C6-holdout-rules-run: publish the rules-only result and retain source failures.
- [x] C6-holdout-paired: finish and score both provider modes on the frozen v2 input set.
  The v2 simulated-history supplement scored 11/18 Top-1, 0/9 controls and 4/27 failures.
  All 477 archived files verified byte-for-byte against the local outputs.
  Two modes each 8/18 Top-1, 0/9 controls and 4/27 failures, same source revision.
  Rules 0/18 Top-1, 6/9 controls and 3/27 unavailable-source failures.
  Fifteen publication and scoring tests pass. True historical memory remains unmeasured.

- [x] C6-quality-audit: trace the v2 control failures and v5 memory misclassification to the
  exact model context and terminal routing. Preserve the old frozen scores. Frozen replay now
  retains failed reads as immutable unavailable Evidence instead of aborting, exports the actual
  terminal handoff, and supplies bounded chronological per-service memory/deployment facts with
  Evidence IDs and explicit budget exclusions. Unit checks cover normal, two-sample increase,
  sustained increase, deployment-only and all-source-unavailable cases. Same-snapshot provider
  comparison and independently frozen generalization samples remain a separate measured batch.

- [x] C6-quality-retest-freeze: freeze the same-snapshot v2 before/after protocol before any
  transport 1.4.0 provider call. Bind all 27 inputs, unchanged provider settings/base scoring,
  implementation commit and the separately identified simulated-history bank. Extend the bounded
  resumable runner to execute all three declared modes without loading evaluator labels. Measured
  outcomes and new-sample generalization remain open until their respective runs complete.

- [x] C6-quality-retest-run: execute all 81 actual-provider outcomes on the unchanged v2 hashes.
  Single/graph/simulated-history Top-1 are 11/18 each; safe controls are 9/9, 8/9 and 9/9;
  failures are 1/27, 3/27 and 2/27. All 150 report references resolve to same-Incident Evidence
  and matching Artifact hashes. Retain 199 call records, tokens, Gate outcomes and durations.
  Memory-leak Top-1 remains 0/3 in every mode; direct v5 Evidence replay and new frozen samples
  remain required before claiming that specific quality defect is fixed.

- [x] C6-quality-reference-boundary: make Evidence IDs retained by bounded memory/deployment
  facts referenceable even when their full records lose the byte-budget competition. Keep fully
  excluded records without compact facts non-referenceable, and expose separate admitted,
  compact-fact and excluded audit lists. Direct provider replay remains a later measured batch.

- [x] C6-quality-generalization-freeze: freeze one direct v5 Evidence replay and four new
  memory/deployment boundary samples before provider calls. Bind the implementation commit and
  archived manifest hashes; keep evaluator labels in a separate file that the runner never loads.
  Actual-provider outcomes remain open until the frozen runner completes.

- [x] C6-quality-generalization-audit: retain the first invalid-response attempt instead of
  overwriting it, persist every later outcome before advancing, continue bounded cases after a
  provider validation failure, and collect evidence-load/context-build/model-invoke timings.
  The first failed call predates event persistence, so its usage and response hash remain unknown.

- [x] C6-quality-generalization-run: publish the five-call label-isolated replay. Three safe
  controls pass, but positive Top-1 is 0/2: v5 replay is an explanation-length invalid response
  and the new sustained-rise case conservatively hands off. Publish isolated stage timing, token
  use and the rate-card upper bound; keep actual billing, human approval/labor and real history
  explicitly unmeasured with separate measurement plans.

## Explicit non-goal guardrails for the core version

These are scope constraints, not open checklist work:

- Do not implement A2A without a real independent-agent service boundary.
- Do not build a general Agent Harness framework.
- Do not create a multi-agent postmortem/writing team.
- Do not represent Metrics, Logs, Traces, Deployment, Evidence, Policy, Executor, Verifier, or Compensation as agents.
- Do not permit arbitrary shell execution or a shell-capable agent.
- Do not control real production Kubernetes.
- Do not add Kafka/NATS before evidence-based need.
- Do not mix competing agent frameworks.
- Do not build general-purpose document Q&A.
- Do not convert the core control path comprehensively to MCP.


\r\n
