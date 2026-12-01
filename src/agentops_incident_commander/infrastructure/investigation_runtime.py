"""Checkpointed production adapter for leased Diagnosis investigation jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol

from agentops_incident_commander.application.control_plane_observability import (
    ControlPlaneObserver,
)
from agentops_incident_commander.application.investigation_job import InvestigationRunRequest
from agentops_incident_commander.application.job_worker import CancellationProbe
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    DiagnosisRuntimeContext,
    GraphPhase,
    WorkflowControl,
)

InitialStateFactory = Callable[[InvestigationRunRequest], Awaitable[DiagnosisGraphState]]
RuntimeContextFactory = Callable[[InvestigationRunRequest], Awaitable[DiagnosisRuntimeContext]]


class DiagnosisRunner(Protocol):
    async def run_or_resume(
        self, initial_state: DiagnosisGraphState, runtime: DiagnosisRuntimeContext
    ) -> object: ...


@dataclass(frozen=True, slots=True)
class LeaseCancellationControl:
    """Translate the live Incident cancellation probe into deterministic graph control."""

    cancellation_requested: CancellationProbe

    async def decision(
        self, state: DiagnosisGraphState, *, node_name: str, operation_id: str
    ) -> WorkflowControl:
        del state, node_name, operation_id
        return (
            WorkflowControl.CANCEL
            if await self.cancellation_requested()
            else WorkflowControl.CONTINUE
        )


@dataclass(frozen=True, slots=True)
class CheckpointedInvestigationRuntime:
    """Validate Job identity before starting or resuming one durable graph thread."""

    runner: DiagnosisRunner
    initial_state_factory: InitialStateFactory
    context_factory: RuntimeContextFactory

    async def run(
        self,
        request: InvestigationRunRequest,
        *,
        cancellation_requested: CancellationProbe,
        observer: ControlPlaneObserver,
    ) -> None:
        if await cancellation_requested():
            raise asyncio.CancelledError
        initial_state = await self.initial_state_factory(request)
        _require_pristine_bound_state(initial_state, request)
        supplied_context = await self.context_factory(request)
        runtime = replace(
            supplied_context,
            control=LeaseCancellationControl(cancellation_requested),
            observer=observer,
        )
        await self.runner.run_or_resume(initial_state, runtime)


def _require_pristine_bound_state(
    state: DiagnosisGraphState, request: InvestigationRunRequest
) -> None:
    actual_scope = (
        state.tenant_id,
        state.incident_id,
        state.workflow_run_id,
        state.correlation_id,
        state.causation_id,
    )
    expected_scope = (
        request.tenant_id.value,
        request.incident_id.value,
        request.workflow_run_id.value,
        request.correlation_id.value,
        request.causation_id.value,
    )
    if actual_scope != expected_scope:
        raise ValueError("Diagnosis initial state does not match leased Job scope")
    budgets = state.budgets
    if (
        state.phase is not GraphPhase.CONTEXT_LOADING
        or state.checkpoint_sequence != 0
        or state.tool_call_ids
        or state.tool_query_fingerprints
        or state.model_call_ids
        or state.evidence_ids
        or state.gate_decision_fingerprint is not None
        or state.error_code is not None
        or budgets.used_steps != 0
        or budgets.used_replans != 0
        or budgets.used_tool_calls != 0
        or budgets.used_model_calls != 0
        or budgets.used_tokens != 0
        or budgets.used_cost_nanounits != 0
    ):
        raise ValueError("Diagnosis initial state must be pristine")
