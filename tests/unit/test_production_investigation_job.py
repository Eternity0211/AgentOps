"""Production investigation Job registration and scope-binding tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from agentops_incident_commander.application import (
    NOOP_CONTROL_PLANE_OBSERVER,
    ControlPlaneObserver,
)
from agentops_incident_commander.application.investigation_job import (
    INVESTIGATION_JOB_SCHEMA_VERSION,
    INVESTIGATION_JOB_TYPE,
    InvestigationJobHandler,
    InvestigationRunRequest,
    investigation_job_registry,
)
from agentops_incident_commander.application.job_worker import CancellationProbe
from agentops_incident_commander.domain import (
    CausationId,
    CorrelationId,
    IncidentId,
    Job,
    JobFailureRoute,
    JobId,
    JobLease,
    OpaqueIdentifier,
    TenantId,
    WorkflowRunId,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def lease(
    *,
    payload_ref: str = "incident-1",
    job_type: str = INVESTIGATION_JOB_TYPE,
    schema_version: str = INVESTIGATION_JOB_SCHEMA_VERSION,
) -> JobLease:
    return JobLease(
        Job(
            JobId("job-1"),
            TenantId("tenant-1"),
            IncidentId("incident-1"),
            WorkflowRunId("run-1"),
            job_type,
            schema_version,
            OpaqueIdentifier(payload_ref),
            CorrelationId("correlation-1"),
            CausationId("causation-1"),
            50,
            NOW,
            NOW,
            3,
            JobFailureRoute.NEEDS_HUMAN,
        ),
        2,
        OpaqueIdentifier("worker-1"),
        NOW,
        NOW,
        NOW + timedelta(seconds=30),
    )


class Runtime:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[
            tuple[InvestigationRunRequest, CancellationProbe, ControlPlaneObserver]
        ] = []

    async def run(
        self,
        request: InvestigationRunRequest,
        *,
        cancellation_requested: CancellationProbe,
        observer: ControlPlaneObserver,
    ) -> None:
        self.calls.append((request, cancellation_requested, observer))
        if self.error is not None:
            raise self.error


async def active() -> bool:
    return False


@pytest.mark.anyio
async def test_registered_handler_passes_only_typed_immutable_job_scope() -> None:
    runtime = Runtime()
    registry = investigation_job_registry(runtime)
    item = lease()

    assert registry.schemas == ((INVESTIGATION_JOB_TYPE, INVESTIGATION_JOB_SCHEMA_VERSION),)
    handler = registry.resolve(item)
    await handler(item, active, NOOP_CONTROL_PLANE_OBSERVER)

    assert runtime.calls == [
        (
            InvestigationRunRequest(
                JobId("job-1"),
                TenantId("tenant-1"),
                IncidentId("incident-1"),
                WorkflowRunId("run-1"),
                CorrelationId("correlation-1"),
                CausationId("causation-1"),
                2,
            ),
            active,
            NOOP_CONTROL_PLANE_OBSERVER,
        )
    ]


@pytest.mark.anyio
async def test_handler_refuses_schema_and_payload_substitution_before_runtime() -> None:
    runtime = Runtime()
    handler = InvestigationJobHandler(runtime)

    with pytest.raises(ValueError, match="unsupported"):
        await handler(
            lease(job_type="postmortem.generate", schema_version="postmortem/v1"),
            active,
            NOOP_CONTROL_PLANE_OBSERVER,
        )
    with pytest.raises(ValueError, match="does not match"):
        await handler(lease(payload_ref="incident-other"), active, NOOP_CONTROL_PLANE_OBSERVER)
    assert runtime.calls == []


@pytest.mark.anyio
async def test_pre_dispatch_cancellation_preserves_unacknowledged_lease() -> None:
    runtime = Runtime()

    async def cancelled() -> bool:
        return True

    with pytest.raises(asyncio.CancelledError):
        await InvestigationJobHandler(runtime)(lease(), cancelled, NOOP_CONTROL_PLANE_OBSERVER)
    assert runtime.calls == []


@pytest.mark.anyio
async def test_runtime_failure_propagates_to_durable_retry_boundary() -> None:
    runtime = Runtime(RuntimeError("provider detail must not become queue metadata"))

    with pytest.raises(RuntimeError, match="provider detail"):
        await InvestigationJobHandler(runtime)(lease(), active, NOOP_CONTROL_PLANE_OBSERVER)
    assert len(runtime.calls) == 1
