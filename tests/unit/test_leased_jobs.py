"""Durable PostgreSQL work-source lifecycle tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pytest

from agentops_incident_commander.application import NOOP_CONTROL_PLANE_OBSERVER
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
    JobLeaseError,
    OpaqueIdentifier,
    TenantId,
    WorkflowRunId,
)
from agentops_incident_commander.infrastructure import leased_jobs

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def lease() -> JobLease:
    item = Job(
        JobId("job-1"),
        TenantId("tenant-1"),
        IncidentId("incident-1"),
        WorkflowRunId("workflow-1"),
        "workflow.investigate",
        "workflow/v1",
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
        2,
        OpaqueIdentifier("worker-1"),
        NOW,
        NOW,
        NOW + timedelta(seconds=30),
    )


class Transaction:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_: object) -> None:
        return None


class Sessions:
    def __init__(self) -> None:
        self.transactions = 0

    def begin(self) -> Transaction:
        self.transactions += 1
        return Transaction()


class FakeRepository:
    leases: tuple[JobLease, ...] = ()
    cancelled = False
    claims: ClassVar[list[dict[str, Any]]] = []
    heartbeats = 0
    completions = 0
    completion_error: ClassVar[Exception | None] = None
    failures: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, _: object, *, observer: object) -> None:
        assert observer is NOOP_CONTROL_PLANE_OBSERVER

    @classmethod
    def reset(cls) -> None:
        cls.leases = ()
        cls.cancelled = False
        cls.claims = []
        cls.heartbeats = 0
        cls.completions = 0
        cls.completion_error = None
        cls.failures = []

    async def claim(self, _: object, **kwargs: Any) -> tuple[JobLease, ...]:
        self.claims.append(kwargs)
        return self.leases

    async def cancellation_requested(self, *_: object, **__: object) -> bool:
        return self.cancelled

    async def heartbeat(self, *_: object, **__: object) -> JobLease:
        type(self).heartbeats += 1
        return lease()

    async def complete(self, *_: object, **__: object) -> None:
        type(self).completions += 1
        if self.completion_error is not None:
            raise self.completion_error

    async def fail(self, *_: object, **kwargs: Any) -> None:
        self.failures.append(kwargs)


@pytest.fixture(autouse=True)
def fake_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeRepository.reset()
    monkeypatch.setattr(leased_jobs, "JobRepository", FakeRepository)


def source(
    handler: Any,
    sessions: Sessions | None = None,
    *,
    tenant_id: TenantId | None = None,
) -> leased_jobs.PostgresLeasedWorkSource:
    return leased_jobs.PostgresLeasedWorkSource(
        sessions or Sessions(),  # type: ignore[arg-type]
        OpaqueIdentifier("worker-1"),
        JobHandlerRegistry((RegisteredJobHandler("workflow.investigate", "workflow/v1", handler),)),
        observer=NOOP_CONTROL_PLANE_OBSERVER,
        lease_seconds=30,
        clock=lambda: NOW,
        tenant_id=tenant_id,
    )


def test_source_rejects_unsafe_lease_duration() -> None:
    with pytest.raises(ValueError, match="between 3 and 300"):
        leased_jobs.PostgresLeasedWorkSource(
            Sessions(),  # type: ignore[arg-type]
            OpaqueIdentifier("worker-1"),
            JobHandlerRegistry(),
            observer=NOOP_CONTROL_PLANE_OBSERVER,
            lease_seconds=2,
        )


@pytest.mark.anyio
async def test_empty_registry_never_claims() -> None:
    sessions = Sessions()
    work_source = leased_jobs.PostgresLeasedWorkSource(
        sessions,  # type: ignore[arg-type]
        OpaqueIdentifier("worker-1"),
        JobHandlerRegistry(),
        observer=NOOP_CONTROL_PLANE_OBSERVER,
    )

    assert await work_source(4) == ()
    assert sessions.transactions == 0


@pytest.mark.anyio
async def test_claim_probe_and_successful_completion_are_transaction_owned() -> None:
    received: list[tuple[JobLease, bool, object]] = []

    async def handle(item: JobLease, probe: Any, observer: object) -> None:
        received.append((item, await probe(), observer))

    FakeRepository.leases = (lease(),)
    FakeRepository.cancelled = True
    items = await source(handle, tenant_id=TenantId("tenant-1"))(1)

    assert len(items) == 1
    assert await items[0].cancellation_requested() is True
    FakeRepository.cancelled = False
    await items[0].execute(items[0].cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)

    assert FakeRepository.claims[0]["schemas"] == (("workflow.investigate", "workflow/v1"),)
    assert FakeRepository.claims[0]["tenant_id"] == TenantId("tenant-1")
    assert received == [(lease(), False, NOOP_CONTROL_PLANE_OBSERVER)]
    assert FakeRepository.completions == 1
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_handler_failure_persists_only_stable_retry_metadata() -> None:
    async def fail(*_: object) -> None:
        raise RuntimeError("untrusted secret detail")

    FakeRepository.leases = (lease(),)
    item = (await source(fail)(1))[0]
    await item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)

    assert FakeRepository.completions == 0
    assert len(FakeRepository.failures) == 1
    failure = FakeRepository.failures[0]
    assert failure["error"] == "WORK_HANDLER_FAILED"
    assert failure["retry_at"] == NOW + timedelta(seconds=2)


@pytest.mark.anyio
async def test_completion_uncertainty_never_reclassifies_success_as_handler_failure() -> None:
    async def handle(*_: object) -> None:
        return None

    FakeRepository.leases = (lease(),)
    FakeRepository.completion_error = RuntimeError("database acknowledgement uncertain")
    item = (await source(handle)(1))[0]

    with pytest.raises(RuntimeError, match="acknowledgement uncertain"):
        await item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)
    assert FakeRepository.completions == 1
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_process_cancellation_leaves_lease_reclaimable() -> None:
    entered = asyncio.Event()

    async def wait_forever(*_: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    FakeRepository.leases = (lease(),)
    item = (await source(wait_forever)(1))[0]
    task: asyncio.Future[None] = asyncio.ensure_future(
        item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert FakeRepository.completions == 0
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_handler_cancellation_leaves_lease_reclaimable() -> None:
    async def cancel(*_: object) -> None:
        raise asyncio.CancelledError

    FakeRepository.leases = (lease(),)
    item = (await source(cancel)(1))[0]

    with pytest.raises(asyncio.CancelledError):
        await item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)
    assert FakeRepository.completions == 0
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_lease_loss_cancels_handler_without_failing_new_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled = asyncio.Event()

    async def wait_forever(*_: object) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    work_source = source(wait_forever)
    FakeRepository.leases = (lease(),)

    async def lose(_: JobLease) -> None:
        await asyncio.sleep(0)
        raise JobLeaseError("lease moved")

    monkeypatch.setattr(work_source, "_renew", lose)
    item = (await work_source(1))[0]
    with pytest.raises(JobLeaseError, match="lease moved"):
        await item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)
    assert cancelled.is_set()
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_lease_loss_racing_handler_failure_preserves_new_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*_: object) -> None:
        raise RuntimeError("handler failed")

    work_source = source(fail)
    FakeRepository.leases = (lease(),)

    async def lose(_: JobLease) -> None:
        await asyncio.sleep(0)
        raise JobLeaseError("lease moved during failure")

    async def race_wait(
        futures: tuple[asyncio.Future[None], asyncio.Task[None]],
        *,
        return_when: object,
    ) -> tuple[set[asyncio.Future[None]], set[asyncio.Task[None]]]:
        assert return_when is asyncio.FIRST_COMPLETED
        action, renewal = futures
        await asyncio.gather(action, renewal, return_exceptions=True)
        return {action}, {renewal}

    monkeypatch.setattr(work_source, "_renew", lose)
    monkeypatch.setattr(
        "agentops_incident_commander.infrastructure.leased_jobs.asyncio.wait",
        race_wait,
    )
    item = (await work_source(1))[0]
    with pytest.raises(JobLeaseError, match="moved during failure"):
        await item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)
    assert FakeRepository.completions == 0
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_lease_loss_racing_success_blocks_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def finish(*_: object) -> None:
        return None

    work_source = source(finish)
    FakeRepository.leases = (lease(),)

    async def lose(_: JobLease) -> None:
        await asyncio.sleep(0)
        raise JobLeaseError("lease expired at completion boundary")

    async def race_wait(
        futures: tuple[asyncio.Future[None], asyncio.Task[None]],
        *,
        return_when: object,
    ) -> tuple[set[asyncio.Future[None]], set[asyncio.Task[None]]]:
        assert return_when is asyncio.FIRST_COMPLETED
        action, renewal = futures
        await action
        await asyncio.gather(renewal, return_exceptions=True)
        return {action}, {renewal}

    monkeypatch.setattr(work_source, "_renew", lose)
    monkeypatch.setattr(
        "agentops_incident_commander.infrastructure.leased_jobs.asyncio.wait",
        race_wait,
    )
    item = (await work_source(1))[0]
    with pytest.raises(JobLeaseError, match="completion boundary"):
        await item.execute(item.cancellation_requested, NOOP_CONTROL_PLANE_OBSERVER)
    assert FakeRepository.completions == 0
    assert FakeRepository.failures == []


@pytest.mark.anyio
async def test_renew_heartbeats_until_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    async def handle(*_: object) -> None:
        return None

    work_source = source(handle)
    sleeps = 0

    async def bounded_sleep(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(
        "agentops_incident_commander.infrastructure.leased_jobs.asyncio.sleep",
        bounded_sleep,
    )
    with pytest.raises(asyncio.CancelledError):
        await work_source._renew(lease())
    assert FakeRepository.heartbeats == 1
