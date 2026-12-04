"""HTTP-free control-plane worker process composition."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agentops_incident_commander.application import (
    NOOP_CONTROL_PLANE_OBSERVER,
    ControlPlaneObserver,
)
from agentops_incident_commander.application.investigation_job import (
    InvestigationJobRuntime,
    investigation_job_registry,
)
from agentops_incident_commander.application.job_worker import JobHandlerRegistry
from agentops_incident_commander.domain import OpaqueIdentifier
from agentops_incident_commander.infrastructure import create_control_plane_observer
from agentops_incident_commander.infrastructure.leased_jobs import PostgresLeasedWorkSource
from agentops_incident_commander.infrastructure.postgres_artifacts import (
    PostgresArtifactStorage,
    open_postgres_artifact_storage,
)

from .config import ConfigurationError, WorkerSettings
from .diagnosis_config import WorkerDiagnosisSettings
from .diagnosis_runtime import open_production_diagnosis_runtime
from .observability import ProcessControlPlaneObserver, shutdown_process_observer

CancellationProbe = Callable[[], Awaitable[bool]]
WorkHandler = Callable[[CancellationProbe, ControlPlaneObserver], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class WorkItem:
    """A leased job with explicit safe-boundary cancellation access."""

    cancellation_requested: CancellationProbe
    execute: WorkHandler


class WorkItemContract(Protocol):
    """Structural work item accepted from deterministic queue adapters."""

    @property
    def cancellation_requested(self) -> CancellationProbe: ...

    @property
    def execute(self) -> WorkHandler: ...


WorkSource = Callable[[int], Awaitable[Sequence[WorkItemContract]]]
InvestigationRuntimeFactory = Callable[
    [WorkerSettings], AbstractAsyncContextManager[InvestigationJobRuntime]
]
ArtifactInvestigationRuntimeFactory = Callable[
    [WorkerSettings, PostgresArtifactStorage], AbstractAsyncContextManager[InvestigationJobRuntime]
]


class WorkerService:
    """Bounded polling lifecycle that contains no HTTP application."""

    def __init__(
        self,
        settings: WorkerSettings,
        source: WorkSource,
        observer: ControlPlaneObserver = NOOP_CONTROL_PLANE_OBSERVER,
    ) -> None:
        self._settings = settings
        self._source = source
        self._observer = observer

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until shutdown, checking the stop signal between bounded waits."""
        active: set[asyncio.Task[None]] = set()
        while not stop.is_set():
            await self._reap(active)
            capacity = self._settings.max_concurrency - len(active)
            if capacity > 0:
                items = tuple(await self._source(capacity))
                if len(items) > capacity:
                    raise RuntimeError("worker source exceeded requested capacity")
                active.update(
                    asyncio.create_task(self._execute(item, self._observer)) for item in items
                )
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._settings.poll_interval_seconds)
            except TimeoutError:
                continue
        await self._drain(active)

    @staticmethod
    async def _execute(item: WorkItemContract, observer: ControlPlaneObserver) -> None:
        if await item.cancellation_requested():
            return
        await item.execute(item.cancellation_requested, observer)

    @staticmethod
    async def _reap(active: set[asyncio.Task[None]]) -> None:
        done = {task for task in active if task.done()}
        active.difference_update(done)
        if done:
            await asyncio.gather(*done, return_exceptions=True)

    async def _drain(self, active: set[asyncio.Task[None]]) -> None:
        if not active:
            return
        _, pending = await asyncio.wait(active, timeout=self._settings.shutdown_grace_seconds)
        for task in pending:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)


async def serve(
    settings: WorkerSettings,
    stop: asyncio.Event | None = None,
    *,
    source: WorkSource | None = None,
    control_plane_observer: ProcessControlPlaneObserver | None = None,
    telemetry_environment: Mapping[str, str] | None = None,
    investigation_runtime: InvestigationJobRuntime | None = None,
) -> None:
    """Run the worker lifecycle; process signal wiring remains at the CLI boundary."""
    shutdown = asyncio.Event() if stop is None else stop
    observer = (
        control_plane_observer
        if control_plane_observer is not None
        else create_control_plane_observer(
            service_name="agentops-worker",
            environment=telemetry_environment,
        )
    )
    engine = None
    selected_source = source
    if selected_source is None:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        registry = (
            JobHandlerRegistry()
            if investigation_runtime is None
            else investigation_job_registry(investigation_runtime)
        )
        selected_source = PostgresLeasedWorkSource(
            sessions,
            OpaqueIdentifier(settings.worker_id),
            registry,
            observer=observer,
            lease_seconds=settings.lease_seconds,
            tenant_id=settings.investigation_tenant,
        )
    try:
        await WorkerService(settings, selected_source, observer).run(shutdown)
    finally:
        await shutdown_process_observer(observer, process_role="worker")
        if engine is not None:
            await engine.dispose()


async def _run_process(
    settings: WorkerSettings,
    investigation_runtime_factory: InvestigationRuntimeFactory | None = None,
) -> None:
    """Translate process termination signals into cooperative worker shutdown."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {item: signal.getsignal(item) for item in signals}

    def request_stop(_: int, __: object) -> None:
        loop.call_soon_threadsafe(stop.set)

    try:
        for item in signals:
            signal.signal(item, request_stop)
        runtime_context = (
            nullcontext(None)
            if investigation_runtime_factory is None
            else investigation_runtime_factory(settings)
        )
        async with runtime_context as runtime:
            if not stop.is_set():
                await serve(
                    settings,
                    stop,
                    telemetry_environment=os.environ,
                    investigation_runtime=runtime,
                )
    finally:
        for item, handler in previous.items():
            signal.signal(item, handler)


def main(
    argv: Sequence[str] | None = None,
    *,
    investigation_runtime_factory: InvestigationRuntimeFactory | None = None,
    artifact_investigation_runtime_factory: ArtifactInvestigationRuntimeFactory | None = None,
) -> int:
    """Run a worker with an optional runtime factory bound by trusted startup code."""
    if argv:
        raise SystemExit("agentops-worker accepts no arguments")
    settings = WorkerSettings.load(os.environ)
    diagnosis = WorkerDiagnosisSettings.load_optional(os.environ, settings)
    if diagnosis is not None:
        if (
            investigation_runtime_factory is not None
            or artifact_investigation_runtime_factory is not None
        ):
            raise ConfigurationError("Worker Diagnosis cannot be combined with an injected runtime")

        def configured_runtime(
            selected: WorkerSettings, storage: PostgresArtifactStorage
        ) -> AbstractAsyncContextManager[InvestigationJobRuntime]:
            return open_production_diagnosis_runtime(selected, storage, diagnosis)

        artifact_investigation_runtime_factory = configured_runtime
    try:
        if artifact_investigation_runtime_factory is None:
            asyncio.run(_run_process(settings, investigation_runtime_factory))
        else:
            artifacts = settings.artifacts
            if artifacts is None or investigation_runtime_factory is not None:
                raise ConfigurationError(
                    "Artifact-based Worker requires a key file and one runtime factory"
                )
            with open_postgres_artifact_storage(
                settings.database_url, keys=dict(artifacts.keys), write_key=artifacts.write_key
            ) as storage:
                factory = artifact_investigation_runtime_factory
                asyncio.run(
                    _run_process(settings, lambda selected: factory(selected, storage)),
                    loop_factory=asyncio.SelectorEventLoop,
                )
    except KeyboardInterrupt:
        return 0
    return 0
