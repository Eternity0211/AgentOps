"""Trusted registration boundary for durable Diagnosis workflow jobs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from agentops_incident_commander.domain import (
    CausationId,
    CorrelationId,
    IncidentId,
    JobId,
    JobLease,
    TenantId,
    WorkflowRunId,
)

from .control_plane_observability import ControlPlaneObserver
from .job_worker import CancellationProbe, JobHandlerRegistry, RegisteredJobHandler

INVESTIGATION_JOB_TYPE = "workflow.investigate"
INVESTIGATION_JOB_SCHEMA_VERSION = "workflow/v1"


@dataclass(frozen=True, slots=True)
class InvestigationRunRequest:
    """Content-free immutable scope supplied to a server-owned workflow runtime."""

    job_id: JobId
    tenant_id: TenantId
    incident_id: IncidentId
    workflow_run_id: WorkflowRunId
    correlation_id: CorrelationId
    causation_id: CausationId
    attempt: int


class InvestigationJobRuntime(Protocol):
    """Concrete Diagnosis composition injected only by trusted worker startup."""

    async def run(
        self,
        request: InvestigationRunRequest,
        *,
        cancellation_requested: CancellationProbe,
        observer: ControlPlaneObserver,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class InvestigationJobHandler:
    """Validate one leased Job before crossing into the Diagnosis runtime."""

    runtime: InvestigationJobRuntime

    async def __call__(
        self,
        lease: JobLease,
        cancellation_requested: CancellationProbe,
        observer: ControlPlaneObserver,
    ) -> None:
        job = lease.job
        if (job.type, job.schema_version) != (
            INVESTIGATION_JOB_TYPE,
            INVESTIGATION_JOB_SCHEMA_VERSION,
        ):
            raise ValueError("unsupported investigation job schema")
        if job.payload_ref.value != job.incident_id.value:
            raise ValueError("investigation job payload does not match its Incident")
        if await cancellation_requested():
            raise asyncio.CancelledError
        await self.runtime.run(
            InvestigationRunRequest(
                job_id=job.id,
                tenant_id=job.tenant_id,
                incident_id=job.incident_id,
                workflow_run_id=job.workflow_run_id,
                correlation_id=job.correlation_id,
                causation_id=job.causation_id,
                attempt=lease.attempt,
            ),
            cancellation_requested=cancellation_requested,
            observer=observer,
        )


def investigation_job_registry(runtime: InvestigationJobRuntime) -> JobHandlerRegistry:
    """Create the immutable exact-schema registry owned by worker composition."""
    handler = InvestigationJobHandler(runtime)
    return JobHandlerRegistry(
        (
            RegisteredJobHandler(
                INVESTIGATION_JOB_TYPE,
                INVESTIGATION_JOB_SCHEMA_VERSION,
                handler,
            ),
        )
    )
