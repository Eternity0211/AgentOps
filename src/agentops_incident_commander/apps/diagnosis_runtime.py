"""Production Diagnosis lifecycle for the installed Worker command."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from agentops_incident_commander.application import ControlPlaneObserver, ToolAdapter, ToolGateway
from agentops_incident_commander.application.investigation_job import (
    InvestigationJobRuntime,
    InvestigationRunRequest,
)
from agentops_incident_commander.application.job_worker import CancellationProbe
from agentops_incident_commander.application.tool_gateway import ToolIdentity
from agentops_incident_commander.domain import (
    AuditEvent,
    OpaqueIdentifier,
    PromptPurpose,
    ToolRegistry,
)
from agentops_incident_commander.infrastructure.checkpoints import (
    checkpoint_connection_url,
    postgres_diagnosis_checkpointer,
)
from agentops_incident_commander.infrastructure.diagnosis_runtime import DiagnosisWorkflowRunner
from agentops_incident_commander.infrastructure.investigation_runtime import (
    CheckpointedInvestigationRuntime,
)
from agentops_incident_commander.infrastructure.loki_logs import LokiLogBackend
from agentops_incident_commander.infrastructure.persistence.repositories import (
    AuditRepository,
    PromptLifecycleRepository,
)
from agentops_incident_commander.infrastructure.postgres_artifacts import PostgresArtifactStorage
from agentops_incident_commander.infrastructure.production_diagnosis_completion import (
    PublishingDiagnosisRunner,
)
from agentops_incident_commander.infrastructure.production_diagnosis_evidence import (
    ProductionDiagnosisEvidenceWriter,
)
from agentops_incident_commander.infrastructure.production_diagnosis_services import (
    ProductionDiagnosisServices,
)
from agentops_incident_commander.infrastructure.production_model import DeepSeekDiagnosisTransport
from agentops_incident_commander.infrastructure.production_model_invoker import (
    ProductionDiagnosisModelInvoker,
)
from agentops_incident_commander.infrastructure.prometheus_metrics import PrometheusMetricBackend
from agentops_incident_commander.infrastructure.tempo_traces import TempoTraceBackend
from agentops_incident_commander.infrastructure.tool_adapters import (
    query_logs_definition,
    query_metrics_definition,
    query_traces_definition,
)
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    DiagnosisRuntimeContext,
    build_diagnosis_graph,
)

from .config import ConfigurationError, WorkerSettings
from .diagnosis_config import WorkerDiagnosisSettings


@dataclass(frozen=True, slots=True)
class _ToolAudit:
    sessions: async_sessionmaker[AsyncSession]

    async def append(self, event: AuditEvent) -> object:
        async with self.sessions.begin() as session:
            return await AuditRepository(session).append(event)


@asynccontextmanager
async def open_production_diagnosis_runtime(
    worker: WorkerSettings, storage: PostgresArtifactStorage, diagnosis: WorkerDiagnosisSettings
) -> AsyncIterator[InvestigationJobRuntime]:
    if worker.investigation_tenant != diagnosis.scope.tenant_id:
        raise ConfigurationError("Worker lease tenant does not match the Diagnosis deployment")
    if worker.recovery_mutation_enabled:
        raise ConfigurationError("Worker Diagnosis requires recovery mutation to be disabled")
    ssl_context = (
        ssl.create_default_context(cafile=diagnosis.telemetry_ca_file)
        if diagnosis.telemetry_ca_file is not None
        else None
    )
    tenant = diagnosis.scope.tenant_id
    scopes = frozenset(
        (service, diagnosis.scope.environment) for service in diagnosis.scope.services
    )
    metrics, logs, traces = (
        query_metrics_definition(),
        query_logs_definition(),
        query_traces_definition(),
    )
    registry = ToolRegistry((metrics, logs, traces))
    adapters: dict[ToolIdentity, ToolAdapter] = {
        metrics.identity: PrometheusMetricBackend(
            diagnosis.prometheus.origin,
            tenant,
            scopes=scopes,
            bearer_token=diagnosis.prometheus.bearer_token,
            ssl_context=ssl_context,
        ).tool_adapter(),
        logs.identity: LokiLogBackend(
            diagnosis.loki.origin,
            tenant,
            diagnosis.loki.organization,
            scopes=scopes,
            bearer_token=diagnosis.loki.bearer_token,
            ssl_context=ssl_context,
        ).tool_adapter(),
        traces.identity: TempoTraceBackend(
            diagnosis.tempo.origin,
            tenant,
            diagnosis.tempo.organization,
            scopes=scopes,
            bearer_token=diagnosis.tempo.bearer_token,
            ssl_context=ssl_context,
        ).tool_adapter(),
    }
    model = DeepSeekDiagnosisTransport(diagnosis.model_api_key)
    engine = create_async_engine(worker.database_url, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with asyncio.timeout(10), sessions() as session:
            prompt = await PromptLifecycleRepository(session).active(tenant, diagnosis.prompt_id)
        if prompt is None or prompt.purpose is not PromptPurpose.DIAGNOSIS:
            raise ConfigurationError("active production Diagnosis Prompt is unavailable")
        evidence = ProductionDiagnosisEvidenceWriter(
            sessions,
            storage,
            artifact_locator=storage.locator,
            encrypted=True,
            lineage_key=bytes.fromhex(diagnosis.lineage_key_hex.get_secret_value()),
        )
        connection_url = checkpoint_connection_url(worker.database_url)
        async with postgres_diagnosis_checkpointer(
            connection_url, initialize_schema=False
        ) as saver:
            runner = DiagnosisWorkflowRunner(build_diagnosis_graph(checkpointer=saver))

            class Runtime:
                async def run(
                    self,
                    request: InvestigationRunRequest,
                    *,
                    cancellation_requested: CancellationProbe,
                    observer: ControlPlaneObserver,
                ) -> None:
                    gateway = ToolGateway(
                        registry,
                        adapters,
                        _ToolAudit(sessions),
                        audit_id_factory=lambda: f"diagnosis-tool-{uuid4().hex}",
                        observer=observer,
                    )
                    invoker = ProductionDiagnosisModelInvoker(
                        sessions,
                        model,
                        diagnosis.rate_card,
                        observer,
                        artifact_storage=storage,
                        gateway=gateway,
                        investigation_scope=diagnosis.scope,
                    )
                    services = ProductionDiagnosisServices(sessions, invoker, storage, evidence)

                    async def initial(job: InvestigationRunRequest) -> DiagnosisGraphState:
                        return await services.initial_state(
                            job, prompt_id=diagnosis.prompt_id, budgets=diagnosis.budgets
                        )

                    async def context(_: InvestigationRunRequest) -> DiagnosisRuntimeContext:
                        return services.context()

                    publishing_runner = PublishingDiagnosisRunner(
                        runner, sessions, request, OpaqueIdentifier(worker.worker_id)
                    )
                    await CheckpointedInvestigationRuntime(publishing_runner, initial, context).run(
                        request,
                        cancellation_requested=cancellation_requested,
                        observer=observer,
                    )

            yield Runtime()
    finally:
        await engine.dispose()
