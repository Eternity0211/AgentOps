"""Dispatch only checkpoint-authorized Diagnosis reads and publish durable Evidence references."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application.tool_gateway import ToolCallRequest, ToolCallResult
from agentops_incident_commander.domain import (
    ActorId,
    CausationId,
    CorrelationId,
    EvidenceId,
    IncidentId,
    InvalidDomainValueError,
    Principal,
    PromptInjectionStatus,
    Role,
    TenantId,
    ToolCallId,
    WorkflowRunId,
)
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    EvidencePersistenceResult,
    node_operation_id,
)

from .persistence.diagnosis_read_effects import PostgresDiagnosisReadEffects
from .production_diagnosis_planner import CommittedDiagnosisReads, ProductionDiagnosisPlanner

ReadEvidenceSink = Callable[[ToolCallRequest, ToolCallResult], Awaitable[EvidenceId]]


class ProductionDiagnosisReads:
    """Worker-owned implementation of the graph's read and Evidence-reference methods."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        planner: ProductionDiagnosisPlanner,
        store_evidence: ReadEvidenceSink,
    ) -> None:
        self._planner = planner
        self._effects = PostgresDiagnosisReadEffects(sessions)
        self._store_evidence = store_evidence

    async def load_tool_batches(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> tuple[tuple[str, ...], ...]:
        _require_operation(state, "execute_read_tools", operation_id)
        plan = await self._planner.restore_reads(state)
        return tuple(tuple(call.call_id.value for call in wave) for wave in _waves(state, plan))

    async def execute_read_tool(
        self, state: DiagnosisGraphState, tool_call_id: str, *, operation_id: str
    ) -> None:
        _require_operation(state, f"execute_read_tools:{tool_call_id}", operation_id)
        plan = await self._planner.restore_reads(state)
        waves = _waves(state, plan)
        for index, wave in enumerate(waves):
            for call in wave:
                if call.call_id.value == tool_call_id:
                    for prior_wave in waves[:index]:
                        for prior_call in prior_wave:
                            await self._effects.evidence(prior_call)
                    await self._execute(call)
                    return
        raise InvalidDomainValueError("Diagnosis operation is not a pending compiled read")

    async def persist_evidence(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> EvidencePersistenceResult:
        _require_operation(state, "persist_evidence", operation_id)
        plan = await self._planner.restore_reads(state, completed=True)
        evidence_ids = []
        for wave in _waves(state, plan):
            for call in wave:
                evidence = await self._effects.evidence(call)
                if evidence.prompt_injection_status is PromptInjectionStatus.NONE:
                    evidence_ids.append(evidence.id.value)
        if not evidence_ids:
            raise InvalidDomainValueError("Diagnosis reads produced no model-eligible Evidence")
        return EvidencePersistenceResult(tuple(evidence_ids))

    async def _execute(self, call: ToolCallRequest) -> None:
        if await self._effects.claim(call) is not None:
            return
        result = await self._planner.gateway.invoke_diagnosis(call)
        evidence_id = await self._store_evidence(call, result)
        await self._effects.complete(call, evidence_id)


def _waves(
    state: DiagnosisGraphState, committed: CommittedDiagnosisReads
) -> tuple[tuple[ToolCallRequest, ...], ...]:
    principal = Principal(
        ActorId("agentops-diagnosis-worker"), TenantId(state.tenant_id), frozenset({Role.VIEWER})
    )
    by_group: dict[int, list[ToolCallRequest]] = {}
    for ref, call in zip(committed.plan.calls, committed.calls, strict=True):
        request = ToolCallRequest.from_mapping(
            call_id=ToolCallId(ref.call_id),
            tool_name=call.tool_name,
            tool_version=call.tool_version,
            incident_id=IncidentId(state.incident_id),
            workflow_run_id=WorkflowRunId(state.workflow_run_id),
            principal=principal,
            correlation_id=CorrelationId(state.correlation_id),
            causation_id=CausationId(state.causation_id),
            arguments=json.loads(call.arguments_json),
        )
        by_group.setdefault(call.parallel_group, []).append(request)
    return tuple(tuple(by_group[group]) for group in sorted(by_group))


def _require_operation(state: DiagnosisGraphState, node: str, operation_id: str) -> None:
    if operation_id != node_operation_id(state, node):
        raise InvalidDomainValueError("Diagnosis read operation does not match graph state")
