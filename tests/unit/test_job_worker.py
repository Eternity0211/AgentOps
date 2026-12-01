"""Exact allowlist tests for durable worker handler registration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agentops_incident_commander.application.job_worker import (
    JobHandlerRegistry,
    RegisteredJobHandler,
)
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

NOW = datetime(2026, 11, 30, tzinfo=UTC)


async def handler(*_: object) -> None:
    return None


def lease(*, job_type: str = "workflow.investigate", version: str = "workflow/v1") -> JobLease:
    item = Job(
        JobId("job-1"),
        TenantId("tenant-1"),
        IncidentId("incident-1"),
        WorkflowRunId("workflow-1"),
        job_type,
        version,
        OpaqueIdentifier("payload-1"),
        CorrelationId("correlation-1"),
        CausationId("causation-1"),
        50,
        NOW,
        NOW,
        3,
        JobFailureRoute.NEEDS_HUMAN,
    )
    return JobLease(
        item,
        1,
        OpaqueIdentifier("worker-1"),
        NOW,
        NOW,
        NOW + timedelta(seconds=30),
    )


def test_registry_resolves_only_exact_registered_schema() -> None:
    registry = JobHandlerRegistry(
        (RegisteredJobHandler("workflow.investigate", "workflow/v1", handler),)
    )

    assert registry.schemas == (("workflow.investigate", "workflow/v1"),)
    assert registry.resolve(lease()) is handler
    with pytest.raises(LookupError, match="not registered"):
        registry.resolve(lease(version="workflow/v2"))


def test_registry_rejects_invalid_and_duplicate_registrations() -> None:
    with pytest.raises(ValueError, match="dotted lowercase"):
        RegisteredJobHandler("Unsafe", "workflow/v1", handler)
    with pytest.raises(ValueError, match="name/vN"):
        RegisteredJobHandler("workflow.investigate", "latest", handler)
    with pytest.raises(TypeError, match="callable"):
        RegisteredJobHandler("workflow.investigate", "workflow/v1", None)  # type: ignore[arg-type]
    registration = RegisteredJobHandler("workflow.investigate", "workflow/v1", handler)
    with pytest.raises(ValueError, match="duplicate"):
        JobHandlerRegistry((registration, registration))


def test_empty_registry_exposes_no_claimable_schema() -> None:
    assert JobHandlerRegistry().schemas == ()
