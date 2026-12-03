"""Transaction-owning ports for workflows that span multiple repository operations."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application.prompt_registry import PromptLifecycleChange
from agentops_incident_commander.domain import (
    Artifact,
    AuditEvent,
    Evidence,
    EvidenceId,
    IncidentId,
    InvalidDomainValueError,
    ModelCallId,
    ModelCallStatus,
    ModelCallTrace,
    PromptDefinition,
    PromptId,
    SemanticVersion,
    TenantId,
)
from agentops_incident_commander.domain.model_calls import ModelCallReservation, WorkflowModelBudget
from agentops_incident_commander.workflows import DiagnosisReportRecord

from .models import ModelCallBudgetReservationRow, ModelCallTraceRow
from .repositories import (
    DiagnosisReportRepository,
    EvidenceRepository,
    ModelCallTraceRepository,
    PromptLifecycleRepository,
)


class PostgresWorkflowEvidenceStore:
    """Commit immutable Evidence before the workflow publishes its identifiers."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def add(self, evidence: Evidence, artifact: Artifact) -> None:
        async with self._sessions.begin() as session:
            await EvidenceRepository(session).add(evidence, artifact)

    async def get(
        self, evidence_id: EvidenceId, *, tenant_id: TenantId, incident_id: IncidentId
    ) -> Evidence | None:
        async with self._sessions() as session:
            return await EvidenceRepository(session).get(
                evidence_id, tenant_id=tenant_id, incident_id=incident_id
            )


class PostgresWorkflowPromptStore:
    """Resolve exact registrations and atomically commit lifecycle plus audit."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def resolve(
        self, tenant_id: TenantId, prompt_id: PromptId, version: SemanticVersion
    ) -> PromptDefinition | None:
        async with self._sessions() as session:
            return await PromptLifecycleRepository(session).resolve(tenant_id, prompt_id, version)

    async def active(self, tenant_id: TenantId, prompt_id: PromptId) -> PromptDefinition | None:
        async with self._sessions() as session:
            return await PromptLifecycleRepository(session).active(tenant_id, prompt_id)

    async def apply(self, change: PromptLifecycleChange, audit_event: AuditEvent) -> None:
        async with self._sessions.begin() as session:
            await PromptLifecycleRepository(session).apply(change, audit_event)


class PostgresWorkflowModelTraceStore:
    """Durably commit model-call start before dispatch, and finish plus audit afterward."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        max_calls_per_workflow: int = 4,
        budget: WorkflowModelBudget | None = None,
        reservation: ModelCallReservation | None = None,
        success_effect: Callable[[AsyncSession, ModelCallTrace], Awaitable[None]] | None = None,
    ) -> None:
        if type(max_calls_per_workflow) is not int or not 1 <= max_calls_per_workflow <= 128:
            raise InvalidDomainValueError("workflow model-call budget must be between 1 and 128")
        self._sessions = sessions
        self._max_calls = max_calls_per_workflow
        if (budget is None) != (reservation is None):
            raise InvalidDomainValueError("production model budget and reservation must be paired")
        self._budget = budget
        self._reservation = reservation
        self._success_effect = success_effect
        self._policy_fingerprint = None
        if budget is not None:
            policy = (
                f"model-budget/v1:{max_calls_per_workflow}:"
                f"{budget.max_tokens}:{budget.max_cost_nanounits}"
            )
            if budget.pricing_fingerprint is not None:
                policy += f":{budget.pricing_fingerprint.value}"
            self._policy_fingerprint = hashlib.sha256(policy.encode()).hexdigest()

    async def start(self, trace: ModelCallTrace, audit_event: AuditEvent) -> None:
        async with self._sessions.begin() as session:
            scope = f"model-budget:{trace.tenant_id.value}:{trace.workflow_run_id.value}"
            key = int.from_bytes(hashlib.sha256(scope.encode()).digest()[:8], signed=True)
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
            reservation_row = await self._reserve(session, trace)
            if (
                reservation_row is not None
                and await session.get(ModelCallTraceRow, trace.id.value) is not None
            ):
                raise InvalidDomainValueError("production model operation was already attempted")
            await ModelCallTraceRepository(session).start(trace, audit_event)
            if reservation_row is not None:
                session.add(reservation_row)

    async def _reserve(
        self, session: AsyncSession, trace: ModelCallTrace
    ) -> ModelCallBudgetReservationRow | None:
        row = ModelCallTraceRow
        reserve = ModelCallBudgetReservationRow
        stats = (
            await session.execute(
                select(
                    func.count(row.id),
                    func.count(reserve.call_id),
                    func.coalesce(func.sum(reserve.max_input_tokens + row.max_output_tokens), 0),
                    func.coalesce(func.sum(reserve.max_cost_nanounits), 0),
                    func.count(reserve.call_id).filter(
                        reserve.policy_fingerprint != self._policy_fingerprint
                    ),
                    func.count(reserve.call_id).filter(
                        or_(
                            row.input_tokens > reserve.max_input_tokens,
                            row.output_tokens > row.max_output_tokens,
                            row.cost_nanounits > reserve.max_cost_nanounits,
                            row.currency != "USD",
                        )
                    ),
                )
                .select_from(row)
                .outerjoin(reserve, reserve.call_id == row.id)
                .where(
                    row.tenant_id == trace.tenant_id.value,
                    row.workflow_run_id == trace.workflow_run_id.value,
                )
            )
        ).one()
        calls, reserved_calls, tokens, cost, changed_policy, overruns = stats
        if calls >= self._max_calls:
            raise InvalidDomainValueError("durable workflow model-call budget exhausted")
        budget, requested, policy = self._budget, self._reservation, self._policy_fingerprint
        if budget is None or requested is None or policy is None:
            if reserved_calls:
                raise InvalidDomainValueError("workflow model budget policy does not match")
            return None
        if calls != reserved_calls or changed_policy:
            raise InvalidDomainValueError("workflow model budget policy does not match")
        if overruns:
            raise InvalidDomainValueError("workflow model usage exceeded a prior reservation")
        if tokens + requested.max_input_tokens + trace.max_output_tokens > budget.max_tokens:
            raise InvalidDomainValueError("durable workflow model token budget exhausted")
        if cost + requested.max_cost_nanounits > budget.max_cost_nanounits:
            raise InvalidDomainValueError("durable workflow model cost budget exhausted")
        return reserve(
            call_id=trace.id.value,
            max_input_tokens=requested.max_input_tokens,
            max_cost_nanounits=requested.max_cost_nanounits,
            policy_fingerprint=policy,
        )

    async def finish(
        self, expected: ModelCallTrace, completed: ModelCallTrace, audit_event: AuditEvent
    ) -> None:
        async with self._sessions.begin() as session:
            await ModelCallTraceRepository(session).finish(expected, completed, audit_event)
            if completed.status is ModelCallStatus.SUCCEEDED and self._success_effect is not None:
                await self._success_effect(session, completed)

    async def get(self, tenant_id: TenantId, call_id: ModelCallId) -> ModelCallTrace | None:
        async with self._sessions() as session:
            return await ModelCallTraceRepository(session).get(tenant_id, call_id)


class PostgresWorkflowDiagnosisReportStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def latest(
        self, *, tenant_id: TenantId, incident_id: IncidentId
    ) -> DiagnosisReportRecord | None:
        async with self._sessions() as session:
            return await DiagnosisReportRepository(session).latest(
                tenant_id=tenant_id, incident_id=incident_id
            )

    async def record(
        self, record: DiagnosisReportRecord, audit_event: AuditEvent
    ) -> DiagnosisReportRecord:
        async with self._sessions.begin() as session:
            return await DiagnosisReportRepository(session).record(record, audit_event)
