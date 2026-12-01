"""Checkpointed production investigation runtime boundary tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from agentops_incident_commander.application import (
    NOOP_CONTROL_PLANE_OBSERVER,
    ControlPlaneObservation,
)
from agentops_incident_commander.application.investigation_job import InvestigationRunRequest
from agentops_incident_commander.domain import (
    CausationId,
    CorrelationId,
    IncidentId,
    JobId,
    TenantId,
    WorkflowRunId,
)
from agentops_incident_commander.infrastructure.investigation_runtime import (
    CheckpointedInvestigationRuntime,
    LeaseCancellationControl,
)
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    DiagnosisRuntimeContext,
    GraphBudgetState,
    GraphPhase,
    GraphPromptReference,
    WorkflowControl,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def request() -> InvestigationRunRequest:
    return InvestigationRunRequest(
        JobId("job-1"),
        TenantId("tenant-1"),
        IncidentId("incident-1"),
        WorkflowRunId("run-1"),
        CorrelationId("correlation-1"),
        CausationId("causation-1"),
        1,
    )


def state(**changes: Any) -> DiagnosisGraphState:
    value = DiagnosisGraphState(
        state_schema_version="1.3.0",
        graph_version="1.0.0",
        tenant_id="tenant-1",
        incident_id="incident-1",
        workflow_run_id="run-1",
        correlation_id="correlation-1",
        causation_id="causation-1",
        phase=GraphPhase.CONTEXT_LOADING,
        budgets=GraphBudgetState(
            max_steps=4,
            used_steps=0,
            max_replans=1,
            used_replans=0,
            max_tool_calls=4,
            used_tool_calls=0,
            max_model_calls=2,
            used_model_calls=0,
            max_tokens=4096,
            used_tokens=0,
            max_cost_nanounits=1_000_000,
            used_cost_nanounits=0,
        ),
        prompt=GraphPromptReference(
            prompt_id="diagnosis",
            version="1.0.0",
            content_fingerprint="a" * 64,
        ),
        checkpoint_sequence=0,
        updated_at=NOW,
    )
    return value.model_copy(update=changes)


def context() -> DiagnosisRuntimeContext:
    return DiagnosisRuntimeContext(
        cast(Any, object()),
        cast(Any, object()),
        cast(Any, object()),
    )


class Observer:
    def __init__(self) -> None:
        self.values: list[ControlPlaneObservation] = []

    def record(self, value: ControlPlaneObservation) -> None:
        self.values.append(value)


class Runner:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[DiagnosisGraphState, DiagnosisRuntimeContext]] = []

    async def run_or_resume(
        self, initial_state: DiagnosisGraphState, runtime: DiagnosisRuntimeContext
    ) -> object:
        self.calls.append((initial_state, runtime))
        if self.error is not None:
            raise self.error
        return object()


@pytest.mark.anyio
async def test_runtime_binds_live_control_observer_and_invokes_resume_runner() -> None:
    runner = Runner()
    built_states: list[InvestigationRunRequest] = []
    built_contexts: list[InvestigationRunRequest] = []
    selected_observer = Observer()

    async def initial(item: InvestigationRunRequest) -> DiagnosisGraphState:
        built_states.append(item)
        return state()

    async def runtime_context(item: InvestigationRunRequest) -> DiagnosisRuntimeContext:
        built_contexts.append(item)
        return context()

    checks = 0

    async def cancellation_requested() -> bool:
        nonlocal checks
        checks += 1
        return False

    runtime = CheckpointedInvestigationRuntime(runner, initial, runtime_context)
    await runtime.run(
        request(), cancellation_requested=cancellation_requested, observer=selected_observer
    )

    assert built_states == built_contexts == [request()]
    assert checks == 1
    assert len(runner.calls) == 1
    initial_state, bound_context = runner.calls[0]
    assert initial_state == state()
    assert bound_context.observer is selected_observer
    assert isinstance(bound_context.control, LeaseCancellationControl)
    assert (
        await bound_context.control.decision(
            initial_state, node_name="load_context", operation_id="a" * 64
        )
        is WorkflowControl.CONTINUE
    )


@pytest.mark.anyio
async def test_live_control_routes_node_boundary_cancellation() -> None:
    decisions = iter((False, True))

    async def cancellation_requested() -> bool:
        return next(decisions)

    control = LeaseCancellationControl(cancellation_requested)
    assert (
        await control.decision(state(), node_name="plan", operation_id="a" * 64)
        is WorkflowControl.CONTINUE
    )
    assert (
        await control.decision(state(), node_name="plan", operation_id="a" * 64)
        is WorkflowControl.CANCEL
    )


@pytest.mark.anyio
async def test_pre_dispatch_cancellation_creates_no_state_or_checkpoint() -> None:
    runner = Runner()
    factory_calls = 0

    async def must_not_build(_: InvestigationRunRequest) -> DiagnosisGraphState:
        nonlocal factory_calls
        factory_calls += 1
        return state()

    async def cancelled() -> bool:
        return True

    runtime = CheckpointedInvestigationRuntime(
        runner,
        must_not_build,
        cast(Any, must_not_build),
    )
    with pytest.raises(asyncio.CancelledError):
        await runtime.run(
            request(),
            cancellation_requested=cancelled,
            observer=NOOP_CONTROL_PLANE_OBSERVER,
        )
    assert factory_calls == 0
    assert runner.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("tenant_id", "tenant-other"),
        ("incident_id", "incident-other"),
        ("workflow_run_id", "run-other"),
        ("correlation_id", "correlation-other"),
        ("causation_id", "causation-other"),
    ],
)
async def test_runtime_rejects_every_identity_substitution(field: str, replacement: str) -> None:
    runner = Runner()
    context_calls = 0

    async def initial(_: InvestigationRunRequest) -> DiagnosisGraphState:
        return state(**{field: replacement})

    async def runtime_context(_: InvestigationRunRequest) -> DiagnosisRuntimeContext:
        nonlocal context_calls
        context_calls += 1
        return context()

    runtime = CheckpointedInvestigationRuntime(runner, initial, runtime_context)
    with pytest.raises(ValueError, match="does not match"):
        await runtime.run(request(), cancellation_requested=lambda: _false(), observer=Observer())
    assert context_calls == 0
    assert runner.calls == []


async def _false() -> bool:
    return False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "changes",
    [
        {"phase": GraphPhase.PLANNING},
        {"checkpoint_sequence": 1},
        {"tool_call_ids": ("tool-1",)},
        {"error_code": "NOT_PRISTINE"},
        {
            "budgets": GraphBudgetState(
                max_steps=4,
                used_steps=1,
                max_replans=1,
                used_replans=0,
                max_tool_calls=4,
                used_tool_calls=0,
                max_model_calls=2,
                used_model_calls=0,
                max_tokens=4096,
                used_tokens=0,
                max_cost_nanounits=1_000_000,
                used_cost_nanounits=0,
            )
        },
    ],
)
async def test_runtime_rejects_non_pristine_initial_state(changes: dict[str, Any]) -> None:
    runner = Runner()

    async def initial(_: InvestigationRunRequest) -> DiagnosisGraphState:
        return state(**changes)

    runtime = CheckpointedInvestigationRuntime(runner, initial, cast(Any, object()))
    with pytest.raises(ValueError, match="pristine"):
        await runtime.run(
            request(), cancellation_requested=_false, observer=NOOP_CONTROL_PLANE_OBSERVER
        )
    assert runner.calls == []


@pytest.mark.anyio
async def test_factory_and_runner_failures_propagate() -> None:
    async def fail_state(_: InvestigationRunRequest) -> DiagnosisGraphState:
        raise RuntimeError("state factory failed")

    async def valid_state(_: InvestigationRunRequest) -> DiagnosisGraphState:
        return state()

    async def fail_context(_: InvestigationRunRequest) -> DiagnosisRuntimeContext:
        raise RuntimeError("context factory failed")

    async def valid_context(_: InvestigationRunRequest) -> DiagnosisRuntimeContext:
        return context()

    cases = (
        (Runner(), fail_state, valid_context, "state factory"),
        (Runner(), valid_state, fail_context, "context factory"),
        (Runner(RuntimeError("runner failed")), valid_state, valid_context, "runner"),
    )
    for runner, initial, runtime_context, match in cases:
        runtime = CheckpointedInvestigationRuntime(runner, initial, runtime_context)
        with pytest.raises(RuntimeError, match=match):
            await runtime.run(
                request(), cancellation_requested=_false, observer=NOOP_CONTROL_PLANE_OBSERVER
            )
