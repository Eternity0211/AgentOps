# Control-plane process composition

The Phase 2 control plane has two explicit installed entry points:

- `agentops-api` owns FastAPI/HTTP composition and exposes `/healthz` plus database-bound
  `/readyz`;
- `agentops-worker` owns the asynchronous polling lifecycle and exposes no HTTP application.

`/healthz` is an effect-free process-liveness response. `/readyz` performs one bounded `SELECT 1`
through the runtime URL and returns only `ready` or `unavailable`; connection text and credentials
never enter the HTTP response. The same content-free check is installed as
`agentops-database-ready` for worker/container health checks without starting either long-running
process.

The production application image is built from `Dockerfile.control-plane`. Both build stages pin
the reviewed Python base by immutable digest. The builder installs the frozen production lock only;
the runtime contains the resulting virtual environment, Alembic configuration and migrations, and
the role-grant SQL, but not the repository test suite or development dependencies. It runs as
numeric UID/GID `10001:10001` and defaults to `agentops-api`. The exact same immutable image is used
for the worker by overriding the command with `agentops-worker`; API and worker remain separate
processes and deployments. Runtime secrets must be mounted read-only and selected through the
corresponding `_FILE` setting. The image supports a read-only root filesystem with a bounded
temporary filesystem supplied by the deployment.

Both require a database URL using the `postgresql+asyncpg` driver. Development and isolated tests
may set `AGENTOPS_DATABASE_URL` directly; a deployment may instead set
`AGENTOPS_DATABASE_URL_FILE` to an absolute read-only secret path. Supplying both fails closed.
Secret files are limited to 4,096 UTF-8 bytes, and diagnostics never include their content. The API
additionally accepts bounded `AGENTOPS_API_HOST` and `AGENTOPS_API_PORT` settings. The worker
requires a stable opaque `AGENTOPS_WORKER_ID`, poll interval, concurrency limit, and shutdown grace
period through
`AGENTOPS_WORKER_POLL_SECONDS`, `AGENTOPS_WORKER_CONCURRENCY`, and
`AGENTOPS_WORKER_SHUTDOWN_GRACE_SECONDS`. `AGENTOPS_WORKER_LEASE_SECONDS` bounds PostgreSQL lease
ownership to 3–300 seconds and drives heartbeat at one third of that duration. Missing, malformed,
or out-of-range values fail before either process begins serving. Error messages name the setting
but never echo its value, so a credential-bearing database URL is not disclosed.

OIDC client authentication follows the same boundary: `AGENTOPS_OIDC_CLIENT_SECRET` remains
available for isolated tests, while deployments use `AGENTOPS_OIDC_CLIENT_SECRET_FILE`. The two
forms are mutually exclusive. A public PKCE client may omit both when its provider permits that
mode; no default or example client secret is embedded in the image or repository.

The image also installs the one-shot `agentops-migrate` entry point. The deployment supplies the
database/object-owner URL only to that process, creates the fixed `agentops_runtime` login through
its secret-managed database bootstrap, and never supplies the owner URL to API or worker. The
migrator applies the repository Alembic head, then requires that exact non-owner Role and applies
`control-plane-runtime-grants.sql` in one database transaction. An absent Role, unreadable or
changed grant-script contract, migration failure, or grant failure terminates with a fixed
content-free message. The command does not create, choose, or password-manage the runtime Role.

The worker also owns the only recovery-write composition boundary. The capability remains off
unless `AGENTOPS_RECOVERY_MUTATION_ENABLED=true` is supplied exactly; malformed boolean values
fail startup, and `AGENTOPS_RECOVERY_DISPATCH_TIMEOUT_SECONDS` is bounded to 0.1–300 seconds. The
composition accepts only a typed server-owned deployment backend and wires preflight, immutable
snapshots, PostgreSQL lifecycle execution, the bounded dispatcher, persisted verification, and
transaction-owning PASS/FAIL routers into one `RollbackRecoveryCoordinator`. Disabling the flag
rejects before preflight, snapshot creation, durable claim, or backend invocation. This setting
does not create an API write endpoint or make the model an execution authority.

The API lifespan starts no background worker and has no worker route. The worker module imports no
FastAPI or Uvicorn surface. Its default source is the PostgreSQL JobLease adapter. An immutable
server-owned registry supplies exact `(job type, schema version)` handlers, and the SQL claim is
restricted to that allowlist; a Job can never choose an import, command, endpoint, or handler.
Claims commit before handler invocation. The adapter renews live leases, completes only after a
successful handler, and persists only `WORK_HANDLER_FAILED` plus a bounded retry time after a
handler exception. Cancellation or lease loss cancels local work without acknowledging or failing
the lease, preserving stale-takeover authority. A completion-commit error is likewise uncertain and
is never reclassified as a handler failure or immediately released for blind replay. Every work
item provides a PostgreSQL-backed
Incident-cancellation probe that also refuses a missing, foreign, or expired lease. The worker
requests no more jobs than its available concurrency capacity and rejects a source that violates
that limit.
Each process owns one role-scoped control-plane observer. The API injects its instance into the
Approval HTTP composition; the worker passes its instance to every work handler so graph, model,
tool, gate, checkpoint, job, Approval, and recovery compositions share one exporter lifecycle.
The rollback runtime requires a verifier factory bound to that same observer and reuses it for
execution and failed-verification routing. Neither process installs global SDK providers.
SIGINT/SIGTERM request cooperative shutdown; the worker stops claiming, waits through its bounded
grace period, then cancels overdue local tasks without acknowledging their database lease.
PostgreSQL stale-lease recovery can therefore safely reassign them. The production
`InvestigationJobHandler` owns the exact `workflow.investigate` / `workflow/v1` registration seam.
It rejects a payload reference that does not equal the Job's server-owned Incident, checks
cancellation before dispatch, and exposes only immutable typed Job scope, the live cancellation
probe, and the process observer to an injected Diagnosis runtime. Runtime exceptions cross back to
the lease adapter, which persists only its fixed retry code. The default CLI injects no runtime and
therefore keeps the registry empty and claims no unsupported jobs. The production
`CheckpointedInvestigationRuntime` accepts only a pristine initial graph state whose tenant,
Incident, workflow-run, correlation, and causation identities match that Job. It replaces any
factory-supplied control or observer with the live lease-cancellation control and process observer,
then delegates start/resume to `DiagnosisWorkflowRunner`. Cancellation observed between graph nodes
therefore follows the graph's deterministic CANCEL transition; cancellation before state creation
leaves the lease unacknowledged and creates no checkpoint. A replacement worker resumes an existing
PostgreSQL thread rather than replacing its state, while exact operation identities let service
adapters replay effects committed before a worker exit. The default CLI still has no concrete
workflow-services/model/tool composition, so provider capability cannot yet be claimed or enabled.

The production process topology is defined in `compose.production.yaml` and operated as described
in `PRODUCTION_DEPLOYMENT.md`. It health-gates API and worker on a successful one-shot migration,
keeps both processes off host ports, routes browser traffic through the same-origin console, and
mounts only the role-specific file secrets. Container health proves process/database readiness; it
does not change the default worker limitation above into a live-provider claim.

The repository deliberately does not ship a production Kubernetes provider. A deployment adapter
must be injected by the trusted worker deployment and still receives only the preflight-resolved
typed target and idempotency key. The reference local simulator backend remains test-only.

Tests verify independent settings, fail-closed startup, the API health contract, absence of worker
routes/tasks, the HTTP-free worker source, concurrency saturation, cancellation before and during
work, capacity-contract violation, cooperative signal shutdown, grace-period expiry, both CLI
entry points, keyboard interruption, default-off recovery configuration, malformed/unsafe setting
rejection, single observer creation/injection/bounded shutdown, fail-open exporter shutdown,
transaction-owned PASS/FAIL routing, and the explicitly enabled full rollback chain.

## Leased evaluation consumer

`evaluation/leased_worker.py` commits claims before invoking an injected workflow handler,
renews leases, and persists only fixed failure codes. Cancellation leaves leases reclaimable;
renewal failure cancels the handler without changing queue authority. A failed batch cancels
sibling handlers. This does not yet wire real-model startup or cancel already dispatched
synchronous provider requests. Three PostgreSQL cases cover completion, failure and
heartbeat/cancel/stale takeover.

`RegisteredInvestigationJobHandler` binds `workflow.investigate` / `workflow/v1` leases
to server-owned frozen input and a registered invoker factory. Payload reference, tenant,
Incident, workflow, correlation and causation must match before factory invocation; the
returned invoker must match again before investigation. PostgreSQL evidence/progress and
checkpoint ports are forwarded explicitly. This is an evaluation composition adapter, not
a claim that production startup or mid-investigation restoration is complete.

The combined queue integration now exercises enqueue, committed claim, the registered
investigation handler, SQL Evidence/traces/reports/progress, successful completion and an
empty second claim. Read adapters are server-injected controlled fixtures; provider transport
and checkpoint are controlled/in-memory in this case. It establishes composition, not live
provider quality or complete crash recovery across all effects.

The registered leased-investigation integration now uses the official PostgreSQL saver in
the same database as its SQL queue and domain ports. Its explicit Selector event loop supports
Windows psycopg. Success composition is verified separately from failure-boundary tests;
provider responses remain fixtures and no live quality measurement is implied.
