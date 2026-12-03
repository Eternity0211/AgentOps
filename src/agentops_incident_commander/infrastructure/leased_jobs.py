"""PostgreSQL-backed durable work source with bounded lease renewal."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application import ControlPlaneObserver
from agentops_incident_commander.application.job_worker import (
    CancellationProbe,
    JobHandlerRegistry,
)
from agentops_incident_commander.domain import JobLease, OpaqueIdentifier, TenantId
from agentops_incident_commander.infrastructure.persistence.repositories import JobRepository

WorkHandler = Callable[[CancellationProbe, ControlPlaneObserver], Awaitable[None]]


class LeasedWorkItem:
    """Application-worker compatible work item bound to one committed lease."""

    def __init__(self, cancellation_requested: CancellationProbe, execute: WorkHandler) -> None:
        self.cancellation_requested = cancellation_requested
        self.execute = execute


class PostgresLeasedWorkSource:
    """Claim only registered schemas and retain queue authority in PostgreSQL."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        worker_id: OpaqueIdentifier,
        registry: JobHandlerRegistry,
        *,
        observer: ControlPlaneObserver,
        lease_seconds: float = 30,
        clock: Callable[[], datetime] | None = None,
        tenant_id: TenantId | None = None,
    ) -> None:
        if not 3 <= lease_seconds <= 300:
            raise ValueError("lease duration must be between 3 and 300 seconds")
        self._sessions = sessions
        self._worker_id = worker_id
        self._registry = registry
        self._observer = observer
        self._duration = timedelta(seconds=lease_seconds)
        self._heartbeat_interval = lease_seconds / 3
        self._clock = clock or (lambda: datetime.now(UTC))
        self._tenant_id = tenant_id

    async def __call__(self, capacity: int) -> Sequence[LeasedWorkItem]:
        """Commit claims before returning executable work to the process scheduler."""
        if not self._registry.schemas:
            return ()
        async with self._sessions.begin() as session:
            leases = await JobRepository(session, observer=self._observer).claim(
                self._worker_id,
                now=self._clock(),
                lease_duration=self._duration,
                limit=capacity,
                schemas=self._registry.schemas,
                tenant_id=self._tenant_id,
            )
        return tuple(self._work_item(lease) for lease in leases)

    def _work_item(self, lease: JobLease) -> LeasedWorkItem:
        async def cancellation_requested() -> bool:
            async with self._sessions.begin() as session:
                return await JobRepository(session, observer=self._observer).cancellation_requested(
                    lease.job.id,
                    self._worker_id,
                    now=self._clock(),
                )

        async def execute(probe: CancellationProbe, observer: ControlPlaneObserver) -> None:
            await self._execute(lease, probe, observer)

        return LeasedWorkItem(cancellation_requested, execute)

    async def _renew(self, lease: JobLease) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            async with self._sessions.begin() as session:
                await JobRepository(session, observer=self._observer).heartbeat(
                    lease.job.id,
                    self._worker_id,
                    now=self._clock(),
                    lease_duration=self._duration,
                )

    async def _execute(
        self,
        lease: JobLease,
        cancellation_requested: CancellationProbe,
        observer: ControlPlaneObserver,
    ) -> None:
        handler = self._registry.resolve(lease)
        action: asyncio.Future[None] = asyncio.ensure_future(
            handler(lease, cancellation_requested, observer)
        )
        renewal = asyncio.create_task(self._renew(lease))
        try:
            done, _ = await asyncio.wait((action, renewal), return_when=asyncio.FIRST_COMPLETED)
            if renewal in done:
                await renewal
            try:
                await action
            except asyncio.CancelledError:
                raise
            except Exception:
                if renewal.done():
                    await renewal
                failed_at = self._clock()
                retry_delay = min(60, 2 ** (lease.attempt - 1))
                async with self._sessions.begin() as session:
                    await JobRepository(session, observer=self._observer).fail(
                        lease.job.id,
                        self._worker_id,
                        failed_at=failed_at,
                        retry_at=failed_at + timedelta(seconds=retry_delay),
                        error="WORK_HANDLER_FAILED",
                    )
                return
            if renewal.done():
                await renewal
            async with self._sessions.begin() as session:
                await JobRepository(session, observer=self._observer).complete(
                    lease.job.id,
                    self._worker_id,
                    completed_at=self._clock(),
                )
        except asyncio.CancelledError:
            raise
        finally:
            action.cancel()
            renewal.cancel()
            await asyncio.gather(action, renewal, return_exceptions=True)
