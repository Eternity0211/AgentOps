"""Production ports for the checkpointed, read-only Diagnosis graph."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from hashlib import sha256

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application.diagnosis_prompts import (
    ApprovedDiagnosisPromptResolver,
)
from agentops_incident_commander.application.investigation_job import InvestigationRunRequest
from agentops_incident_commander.domain import (
    ActorId,
    ArtifactStorage,
    AuditEvent,
    AuditEventId,
    AuditTarget,
    CausationId,
    CorrelationId,
    InvalidDomainValueError,
    OpaqueIdentifier,
    PromptId,
    PromptLifecycleStatus,
    PromptPurpose,
    Sha256Digest,
    TenantId,
    utc_now,
)
from agentops_incident_commander.workflows import (
    ContextLoadResult,
    DiagnosisGraphState,
    DiagnosisRuntimeContext,
    EvidencePersistenceResult,
    GateNodeResult,
    GraphBudgetState,
    GraphPhase,
    GraphPromptReference,
    HypothesisNodeResult,
    PlanNodeResult,
    node_operation_id,
)
from agentops_incident_commander.workflows.state import canonical_graph_state_bytes

from .persistence.diagnosis_progress import PostgresDiagnosisProgressRecorder
from .persistence.repositories import AuditRepository
from .persistence.runtime_ports import PostgresWorkflowPromptStore
from .production_diagnosis_planner import ProductionDiagnosisPlanner
from .production_diagnosis_reads import ProductionDiagnosisReads, ReadEvidenceSink
from .production_diagnosis_review import ProductionDiagnosisReview
from .production_model_invoker import ProductionDiagnosisModelInvoker


class ProductionDiagnosisServices:
    """Connect graph ports to the deployed database, model and read-only gateway."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        invoker: ProductionDiagnosisModelInvoker,
        artifacts: ArtifactStorage,
        evidence_sink: ReadEvidenceSink,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = sessions
        self._scope = invoker.planning_context
        self._clock = clock
        self._planner = ProductionDiagnosisPlanner(sessions, invoker)
        self._reads = ProductionDiagnosisReads(sessions, self._planner, evidence_sink)
        self._review = ProductionDiagnosisReview(sessions, invoker, artifacts, clock=clock)
        self._prompts = PostgresWorkflowPromptStore(sessions)

    def context(self) -> DiagnosisRuntimeContext:
        return DiagnosisRuntimeContext(
            self,
            ApprovedDiagnosisPromptResolver(self._prompts),
            PostgresDiagnosisProgressRecorder(self._sessions),
            clock=self._clock,
        )

    async def initial_state(
        self,
        request: InvestigationRunRequest,
        *,
        prompt_id: PromptId,
        budgets: GraphBudgetState,
    ) -> DiagnosisGraphState:
        if request.tenant_id != self._scope.scope.tenant_id:
            raise InvalidDomainValueError("Diagnosis Job is outside the deployment scope")
        prompt = await self._prompts.active(request.tenant_id, prompt_id)
        if (
            prompt is None
            or prompt.status is not PromptLifecycleStatus.ACTIVE
            or prompt.purpose is not PromptPurpose.DIAGNOSIS
        ):
            raise InvalidDomainValueError("active production Diagnosis Prompt is unavailable")
        return DiagnosisGraphState(
            state_schema_version="1.3.0",
            graph_version="1.0.0",
            tenant_id=request.tenant_id.value,
            incident_id=request.incident_id.value,
            workflow_run_id=request.workflow_run_id.value,
            correlation_id=request.correlation_id.value,
            causation_id=request.causation_id.value,
            phase=GraphPhase.CONTEXT_LOADING,
            budgets=budgets,
            prompt=GraphPromptReference(
                prompt_id=prompt.prompt_id.value,
                version=prompt.version.value,
                content_fingerprint=prompt.content_fingerprint.value,
            ),
            checkpoint_sequence=0,
            updated_at=self._clock(),
        )

    async def load_context(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> ContextLoadResult:
        _require_operation(state, GraphPhase.CONTEXT_LOADING, "load_context", operation_id)
        await self._scope.load_incident(state)
        return ContextLoadResult()

    async def plan(self, state: DiagnosisGraphState, *, operation_id: str) -> PlanNodeResult:
        return await self._planner.plan(state, operation_id=operation_id)

    async def load_tool_batches(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> tuple[tuple[str, ...], ...]:
        return await self._reads.load_tool_batches(state, operation_id=operation_id)

    async def execute_read_tool(
        self, state: DiagnosisGraphState, tool_call_id: str, *, operation_id: str
    ) -> None:
        await self._reads.execute_read_tool(state, tool_call_id, operation_id=operation_id)

    async def persist_evidence(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> EvidencePersistenceResult:
        return await self._reads.persist_evidence(state, operation_id=operation_id)

    async def hypothesize(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> HypothesisNodeResult:
        return await self._review.hypothesize(state, operation_id=operation_id)

    async def evaluate_evidence_gate(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> GateNodeResult:
        return await self._review.evaluate_evidence_gate(state, operation_id=operation_id)

    async def record_handoff(self, state: DiagnosisGraphState, *, operation_id: str) -> None:
        _require_operation(state, GraphPhase.HUMAN_HANDOFF, "human_handoff", operation_id)
        incident = await self._scope.load_incident(state)
        event = AuditEvent(
            id=AuditEventId(f"diagnosis-handoff-{operation_id}"),
            tenant_id=TenantId(state.tenant_id),
            type="diagnosis.handed_off",
            event_version=1,
            payload_schema_version="diagnosis-handoff/v1",
            actor_id=ActorId("agentops-diagnosis-worker"),
            correlation_id=CorrelationId(state.correlation_id),
            causation_id=CausationId(state.causation_id),
            target=AuditTarget("diagnosis.handoff", OpaqueIdentifier(incident.id.value)),
            occurred_at=self._clock(),
            request_hash=Sha256Digest(sha256(canonical_graph_state_bytes(state)).hexdigest()),
            result_hash=None,
        )
        lock = int.from_bytes(sha256(event.id.value.encode()).digest()[:8], "big", signed=True)
        async with self._sessions.begin() as session:
            if not await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock}
            ):
                raise InvalidDomainValueError("Diagnosis handoff commit is busy")
            audit = AuditRepository(session)
            replay = await audit.get_for_tenant(event.id, event.tenant_id)
            if replay is None:
                await audit.append(event)
            elif replay.event != replace(event, occurred_at=replay.event.occurred_at):
                raise InvalidDomainValueError("Diagnosis handoff audit binding does not match")


def _require_operation(
    state: DiagnosisGraphState, phase: GraphPhase, name: str, operation_id: str
) -> None:
    if state.phase is not phase or node_operation_id(state, name) != operation_id:
        raise InvalidDomainValueError("Diagnosis operation does not match its checkpoint")
