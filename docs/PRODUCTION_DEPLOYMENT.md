# Production control-plane Compose deployment

`compose.production.yaml` is the production-shaped deployment contract for the AgentOps control
plane. It starts PostgreSQL, a one-shot migrator, API, worker, Next.js console, Prometheus, Loki,
Tempo, the OpenTelemetry Collector, and Grafana. It does not start the diagnosed simulator and it
never mounts evaluation Ground Truth.

## External prerequisites

- Docker Engine and Compose with support for health-gated dependencies, file secrets, read-only
  roots, named volumes, and digest-pinned images.
- The control-plane and console images published to a trusted registry and referenced by immutable
  `@sha256:` digests. Mutable tags are rejected by the repository contract.
- A standards-compliant OIDC provider with the exact issuer, audience, endpoints, client, and
  redirect URI registered in advance.
- Seven operator-created secret files. Keep them outside Git, restrict host access, terminate TLS in
  a trusted reverse proxy, and forward the public origin to the loopback-only console port.

The browser transaction and session cookies are `Secure`, so direct plain-HTTP loopback access is
only suitable for health and deployment rehearsal. A real browser login requires the public HTTPS
origin to match `AGENTOPS_OIDC_REDIRECT_URI`.

For a private OIDC CA, mount the CA bundle read-only into the API service and set
`AGENTOPS_OIDC_CA_FILE` to that absolute container path in a deployment-specific Compose override.
Do not set global `SSL_CERT_FILE`: it changes unrelated client trust, including PostgreSQL driver
behavior. Publicly trusted providers need no override.

## Prepare configuration

Copy `.env.production.example` to an operator-controlled environment file. Replace every
`REQUIRED` marker and every example OIDC host. Create the referenced secret files with exactly one
value each:

- PostgreSQL owner password;
- PostgreSQL `agentops_runtime` password;
- owner URL using `postgresql+asyncpg://` for the migrator only;
- runtime URL using `postgresql+asyncpg://` for API and worker only;
- OIDC client secret;
- Artifact key ring JSON, mounted only by the API and Worker;
- Grafana administrator password.

The two database URLs must use the configured database, distinct users, and URL-encoded
credentials. The bootstrap script creates or rotates only the fixed `agentops_runtime` login. The
migrator owns schema changes and applies the reviewed grants; API and worker never receive the
owner URL.

Set `AGENTOPS_ARTIFACT_KEYS_FILE` to the host path of a JSON object with `write_key` and `keys`.
The `write_key` names one entry in `keys`. Each entry maps an opaque key ID to 64 lowercase hex
characters from 32 cryptographically random bytes. The application accepts at most 16 keys and
reads them from a file only. Use the same ring for both processes and retain previous read keys
until their Artifacts expire or are purged.

Before startup, validate the exact rendered topology:

```text
docker compose --env-file <production.env> --file compose.production.yaml config --quiet
python scripts/check_compose.py
```

The repository check renders with inert sentinel secrets. It validates the exact service,
network, secret, config, volume, command, dependency, resource, health, port, authentication, and
capability allowlists; it does not validate an external provider or secret manager.

## Start and inspect

```text
docker compose --env-file <production.env> --file compose.production.yaml pull
docker compose --env-file <production.env> --file compose.production.yaml up --detach --wait
docker compose --env-file <production.env> --file compose.production.yaml ps --all
```

Expected state: `migrate` exits with code zero and every other service becomes healthy. Only the
console and Grafana publish ports, both on `127.0.0.1` by default. API and worker are internal;
browser API and authentication requests pass through the same-origin console proxy.
The Worker health command has a 12-second container limit for interpreter startup and cleanup.
Its database round trip retains the separate 3-second limit.

PostgreSQL drops all capabilities and then receives the exact bootstrap/shutdown set `CHOWN`,
`DAC_OVERRIDE`, `FOWNER`, `KILL`, `SETGID`, and `SETUID`. These permit initialization of a fresh
named volume, downgrade to the image's database user, and signal that downgraded process during
graceful shutdown. No other service receives an added capability. Application roots are read-only,
and writable paths are limited to declared named volumes and bounded tmpfs mounts.

## Provision tenant access and verify OIDC

OIDC authenticates an external identity; AgentOps still owns tenant and role authorization. Before
a user can complete login, an administrator must provision an active `tenants` row, an application
user, the exact issuer/subject binding, and an active `tenant_memberships` row with one or more of
`VIEWER`, `OPERATOR`, `APPROVER`, or `ADMIN`. Provider claims do not create AgentOps roles.

Open `/sign-in`, choose the provisioned tenant, and verify redirect to the configured provider.
After callback, `/api/v1/session` must return only the current server-resolved tenant principal.
An absent session returns 401. Test tenant IDs or direct database inserts used by a rehearsal are
not a production provisioning workflow.

## Stop and recover

```text
docker compose --env-file <production.env> --file compose.production.yaml stop --timeout 50
docker compose --env-file <production.env> --file compose.production.yaml up --detach --wait
```

Named volumes persist across `stop` and `down`. Never add `--volumes` for a production teardown.
The migrator applies the current Alembic head, initializes the locked LangGraph checkpoint schema,
then applies runtime grants. It is safe to rerun after a completed migration and runs before the API
or Worker on startup. Run only one migration task for a given database at a time.
Back up and restore PostgreSQL and the observability volumes using operator-approved procedures;
this Compose file does not claim to provide a backup system, multi-host high availability, managed
TLS, secret rotation, or an external identity service.

## Production Diagnosis Worker

The `agentops-worker` command accepts built-in Diagnosis configuration through
`AGENTOPS_WORKER_DIAGNOSIS_FILE`. Set `AGENTOPS_WORKER_INVESTIGATION_TENANT`, provide the shared
Artifact key ring, and register and activate the named Diagnosis Prompt under that tenant before
starting the Worker. The Worker validates the deployment, checks the active Prompt, and opens
the restricted PostgreSQL checkpointer before it polls. The base Compose file runs without
the Diagnosis settings file and keeps recovery mutation disabled.

Use the checked-in `compose.production.diagnosis.yaml` with the base deployment. In the
private environment file, set `AGENTOPS_WORKER_DIAGNOSIS_FILE` to the absolute host path of the
JSON secret, and set `AGENTOPS_WORKER_DIAGNOSIS_EGRESS_NETWORK` to the dedicated external
network provisioned by your deployment. Apply outbound network policy there for the approved
model and read-only telemetry endpoints. The overlay adds this network and the settings mount
only to the Worker. Keep the external network dedicated to the approved provider path.

```text
docker compose --env-file <production.env> --file compose.production.yaml --file compose.production.diagnosis.yaml config --quiet
docker compose --env-file <production.env> --file compose.production.yaml --file compose.production.diagnosis.yaml up --detach --wait
```

To include the enabled Worker in local acceptance, run
`python scripts/run_production_acceptance.py --worker-resume --enabled-worker`. The enabled
container uses an isolated network and a synthetic Prompt registration. The rehearsal checks
that the installed command claims its own tenant's Job, rejects a service outside the allowlist
before any model call, and leaves another tenant's Job pending.

The version `1.0.0` settings JSON contains `environment`, `services`, `prompt_id`,
`model_api_key`, `rate_card_version`, and the three integer rates
`uncached_input_nanounits_per_million`, `cached_input_nanounits_per_million`, and
`output_nanounits_per_million`. Rates are USD nanounits per million tokens. Set `budgets` using
the [graph budget fields](GRAPH_STATE.md) and initialize all `used_*` values to zero. Supply a
dedicated 32-byte `lineage_key_hex` and `prometheus`, `loki`, and `tempo` objects. Each source
has a trusted HTTPS `origin` and an optional `bearer_token`. Loki and Tempo also require an
`organization` bound to the tenant. Mount an optional CA bundle at the path specified by
`AGENTOPS_WORKER_TELEMETRY_CA_FILE` when the telemetry gateways use a private CA.

A reviewed custom image can still bind a code-owned runtime factory to the same process entry
point when it leaves the built-in settings file unset:

```python
from agentops_incident_commander.apps.worker import main
from your_deployment.runtime import open_investigation_runtime

raise SystemExit(main(investigation_runtime_factory=open_investigation_runtime))
```

The factory receives `WorkerSettings` and yields an `InvestigationJobRuntime`. Its startup
finishes before polling, and its resources stay open until the Worker drains on shutdown.
An unconfigured Worker claims no investigation jobs. Scope the chosen deployment's secrets
and network access to its approved provider and read-only telemetry sources.

Use the checkpointed adapter to bind the tenant, incident, workflow, correlation, and causation
from the leased Job. Open `postgres_diagnosis_checkpointer` with `initialize_schema=False` and use
`checkpoint_connection_url(settings.database_url)` for the restricted runtime connection. The
migration-owner credential stays with the migration task. Before relying on live diagnosis, verify
one successful Job and restart/resume with the exact deployed composition. The standard database
health check confirms database connectivity. Provider availability and Job progression require
separate observation.

The PostgreSQL integration case `test_api_investigation_job_completes_through_worker_service`
exercises the FastAPI command with a test Operator principal, the committed queue record, and
the real Worker service. It verifies that the injected handler sees a durable lease with the
same tenant and workflow scope, and that graceful shutdown drains the Job to `COMPLETED`.
The handler is isolated from external providers for this test.

The production package also provides `DeepSeekDiagnosisTransport` for JSON proposals. It sends
one `deepseek-flash` request to the fixed DeepSeek HTTPS endpoint with separate system and user messages,
an output token limit, no provider tools, and no automatic retries or redirects. It validates
typed JSON and reported token usage before returning. Provider bodies and credentials are
excluded from failure messages. The [provider's JSON protocol](https://api-docs.deepseek.com/guides/json_mode/)
requires explicit JSON instructions in the approved prompt.

The built-in Worker resolves an approved Prompt, prepares tenant-owned redacted context,
reserves the model call and cost budget, and durably records the trace. Provider usage is
reported as tokens. The browser-only acceptance fixture does not contact DeepSeek.
The caller owns pricing and audit policy and should use an approved rate card for cost.

Migration `20261203_0026` installs `model_call_budget_reservations`. Production callers pair
`WorkflowModelBudget` with a `ModelCallReservation` for the worst-case input and total cost.
The model-call start transaction locks the tenant/workflow, adds the registered output token
limit, and commits the reservation with its trace and append-only audit event. The call keeps
its full reservation after failure, success, or process loss. A replacement Worker must use
the same workflow ceilings and cannot mix reserved and legacy calls in a workflow. If settled
usage exceeds a reservation, later starts fail closed. The runtime role can insert and read
reservations. Migration administration retains authority to mutate the table.

`ProductionDiagnosisModelInvoker` binds these pieces for the Planning and Hypothesis graph
nodes. The trusted runtime supplies an `ArtifactStorage` port. The invoker resolves the exact
active, tenant-owned Prompt, then re-reads Evidence references for that tenant and incident.
Input schema `1.2.0` includes Evidence IDs, observation windows, and fixed numeric and enum
summaries from the verified normalized Artifacts. Metric extrema, log severity counts, trace
status counts and longest spans, deployment counts and latest change times, and topology counts
come from the versioned Tool Gateway payloads. Coverage and dropped-record counts are retained
where the tool provides them. Raw Artifacts, free text, labels, locators, and evaluation data stay
outside the request. Log and trace sources require recorded redaction and lineage. Prior Prompt
versions must be re-reviewed for the new input schema. The trusted runtime must still supply the
remaining evidence and tool ports.

Bind `ProductionInvestigationScope` to the deployment tenant, environment and approved service
names. The invoker reads the Incident under that tenant and projects its service, severity and
opening-time query window into both model requests. The lookback defaults to 15 minutes and is
bounded at one hour. The window is stable across retries and replans. Planning also receives the
remaining step and replan budgets and the exact typed catalog derived from the Worker Tool
Gateway. Only supported, enabled, low-risk Evidence reads appear. Hypothesis has no tool catalog.
The catalog is request context for proposing typed plans. Dispatch still requires deterministic
plan compilation and Tool Gateway validation. A missing Incident, unapproved service, exhausted
step budget or empty Planning catalog fails before model reservation and provider dispatch.

`ProductionDiagnosisPlanner` validates versioned model proposals against the exact advertised
catalog, the Incident's approved service and window scope, and remaining budgets. It normalizes UTC
window arguments before checking query fingerprints. Migration `20261203_0027` adds the
`diagnosis_plan_effects` table. A committed row binds the vetted typed proposal to the successful
model call and to a separate hash-only audit event. A replacement planner at the same operation
verifies both bindings and recompiles before returning the same tool call references. If the model
call already completed and the plan transaction never committed, the existing reservation blocks
another provider request. The migration owner applies the runtime grants after migration.

`ProductionDiagnosisReads` restores the compiled calls only when the Planning checkpoint matches
the committed proposal, scope, metering and fingerprints. It schedules deterministic waves and
routes each selected call through the same Tool Gateway used to build its catalog. The runtime
supplies an Evidence sink that commits normalized, redacted Artifact and Evidence data before
returning an ID. The read adapter verifies the returned Evidence tenant, Incident and tool lineage.
The audit ledger commits a claim before any provider I/O and an Evidence reference with a content
hash after completion. Replay rechecks that receipt and reuses the prior Evidence. A claim with
no verified receipt is uncertain and cannot redispatch. The adapter does not record raw tool
results in the audit ledger.

`ProductionDiagnosisEvidenceWriter` supplies that sink. It binds each v1 payload to its exact
Gateway call, result digest and query. It preserves a bounded source-specific observation and
keeps log search text out of the normalized query, retaining a keyed digest for provenance.
Log messages and span names pass telemetry screening and redaction before storage. Suspected
injection produces a quarantine Artifact containing reason codes and counts. Those receipts stay
auditable while the graph excludes their Evidence IDs from model input. All-quarantined reads
stop before Hypothesis.

Bind the writer to the deployed `ArtifactStorage`, its locator and encryption policy, and a
deployment-owned redaction key. The writer creates the immutable object, reads it back to verify
ownership, metadata, bytes and expiry, then commits Evidence metadata and hash-only audit in one
PostgreSQL transaction. A write interrupted before that transaction may leave an unreferenced
Artifact. The read claim blocks another source request.

`open_postgres_artifact_storage` provides the encrypted production Artifact port. Migration
`20261203_0028` installs the create-only object table. Configure identical key rings on Worker and
API, bind the writer to the PostgreSQL locator and encryption setting, and keep the key material
outside the database and image. Worker and API may open independent pools. The API retrieves
verified Artifact bytes through its existing same-tenant Evidence route, with unavailable storage
mapped to HTTP 503. The API entry point binds the port from the mounted key ring. A reviewed
Worker image can use `main(artifact_investigation_runtime_factory=open_runtime)`. The async
factory receives `WorkerSettings` and the managed `PostgresArtifactStorage`. The standard Worker
command validates its configured secrets and leases only registered workflow types.

Set `AGENTOPS_WORKER_INVESTIGATION_TENANT` on a tenant-bound Worker to the same tenant
used by its tool adapters. PostgreSQL applies that boundary when claiming jobs and when
routing exhausted final leases. Each tenant-bound Worker deployment needs its own ID and
approved telemetry scope.

`ProductionDiagnosisReview` commits a typed Hypothesis report with its successful model
trace and both audit records in one PostgreSQL transaction. A report that cites Evidence
outside the checkpoint is rejected with a metered, content-free model failure. For each
candidate, the deterministic Evidence Gate resolves and verifies the immutable Artifacts
and applies the versioned rules. Candidate decisions and the graph route audit commit
together. The Worker can replay a committed report and route from the same checkpoint
without another model request or Artifact read. An uncertain model attempt keeps its
reservation and is never dispatched again automatically. A replayed route records the
historical evaluation, and any downstream write authority must validate its own current
requirements.

`ProductionDiagnosisServices` binds these components to the checkpointed graph. The initial
state includes the leased Job's immutable scope, configured budget limits, and the exact active
tenant Prompt reference. Context loading verifies the Incident belongs to the configured tenant
and service allowlist. The graph uses PostgreSQL for its progress projection and commits a
hash-bound audit event for a manual handoff before acknowledging that graph step. This service
composition is read-only toward the diagnosed system.

The built-in Worker publishes its terminal checkpoint into the Incident before acknowledging the
Job. A diagnosis that passed the Gate moves to `EVIDENCE_REVIEW`. A manual handoff moves through
`EVIDENCE_REVIEW` to `NEEDS_HUMAN`. Publication verifies the current leased investigation,
locks the Incident, and commits the legal transitions and a checkpoint-bound audit atomically.
An exact replay preserves later operator changes. A cancelled Incident takes precedence over
the diagnosis result.

The `PrometheusMetricBackend` implements the data port for `query_metrics` v1. Bind its
`tool_adapter()` to the selected deployment tenant and configure the HTTPS read origin,
approved service/environment pairs, and optional bearer credential in trusted Worker startup.
Deploy recording rules whose metric names match the tool's `MetricName` values and whose
labels are exactly `tenant`, `service`, and `environment`. The backend accepts one series with
those exact labels and verifies its timestamps against the requested grid. Missing samples and
provider annotations mark the window incomplete. The returned tool payload omits the tenant
label and provider annotations. The built-in Worker registers this adapter for the configured tenant.
See the [Prometheus range-query protocol](https://prometheus.io/docs/prometheus/latest/querying/api/#range-queries).

`LokiLogBackend` implements the data port for `query_logs` v1. Configure its HTTPS read gateway,
AgentOps tenant, Loki organization, approved service/environment pairs, and optional gateway
credential in trusted Worker startup. The authenticating gateway must bind its credentials to the
Loki organization and grant read-only access to the range endpoint. Enable Loki multi-tenancy.
At ingestion, set exact `tenant`, `service`, `environment`, and uppercase `severity` stream labels.
The backend checks the response labels and timestamps and requests one extra matching line to
detect truncation. The dropped count is the observed lower bound. Provider metadata and extra
stream labels are discarded. Raw log messages follow the existing Evidence redaction and
quarantine path before use in model context. See the [Loki range API](https://grafana.com/docs/loki/latest/reference/loki-http-api/#query-logs-within-a-range-of-time)
and [gateway authentication requirements](https://grafana.com/docs/loki/latest/operations/authentication/).

`TempoTraceBackend` implements the data port for `query_traces` v1. Configure a tenant-bound,
read-only HTTPS gateway and enable Tempo multi-tenancy. Bind the approved services to the exact
`service.name`, `deployment.environment`, and `agentops.tenant` resource attributes emitted by
the instrumentation. The backend searches through scoped TraceQL, then reads details only by
validated trace ID from the same organization. It checks every returned resource and span
identity and uses a single wall-clock budget across both endpoints. It discards partial traces
and traces outside the exact requested window as whole records. The gateway's typed trace tool
also checks hierarchy and span ordering before Evidence persistence. See the
[Tempo HTTP API](https://grafana.com/docs/tempo/latest/api_docs/).

Configure `DeepSeekRateCard` from reviewed deployment pricing. The version and integer USD
prices bind the workflow budget policy. The invoker estimates input tokens from exact prepared
request bytes plus framing and reserves that estimate with the approved output cap. Provider
usage replaces the estimate in terminal metering. It is checked against the reservation before a
proposal can be used. Usage overrun keeps actual metering and stops later starts for the workflow.
The trace stores the exact request hash and a typed response hash. A deterministic operation ID
prevents a replacement Worker from sending the same logical request again. If a crash left only
the start record, the reservation remains spent and the operation requires workflow failure
handling. This adapter does not reconstruct a previously returned proposal from a hash.
Diagnosis runs use synchronous checkpoint durability so each node starts only after the prior
checkpoint is committed. This protects the resume boundary before a new provider call.

## Reproducible local browser acceptance

After installing the locked Python and console dependencies plus Chromium, run:

```text
uv run --frozen python scripts/run_production_acceptance.py
```

The command builds the locked application images, creates an ignored disposable directory,
generates an ephemeral CA and RSA signing key, starts an acceptance-only HTTPS OIDC provider and
TLS console proxy, starts the production topology, seeds one Viewer membership, and runs Chromium
through Authorization Code + PKCE, token/JWKS verification, Session, allowed Incident listing,
forbidden Approval listing, and logout revocation. It always removes the exact acceptance Compose
project, named volumes, temporary credentials, and generated keys. The fixture auto-authorizes one
synthetic identity; it proves protocol and application wiring, not an external IdP's MFA, account
recovery, uptime, or operational configuration.

See the [versioned verification record](PRODUCTION_CONTROL_PLANE_VERIFICATION.md) for captured
results, exact runtime versions, and manual browser acceptance steps.

Add `--worker-resume` to include the isolated Worker replacement rehearsal. It runs two Worker
containers using the production image, the restricted database role, and the same LangGraph
checkpoint. The first exits abruptly after the Context step commits. The second claims the
expired lease, resumes at Planning, and reaches the deterministic repeated-query handoff without
calling tools. The replacement also reads the encrypted Artifact written by the first process
using the same mounted key ring. The command checks that one Job completed on its second attempt.
This rehearsal uses a disposable project and fixture plan; live-provider and telemetry-source verification is
separate. It leaves the archived browser-only transcript and command unchanged.
