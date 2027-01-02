"""Development-only PostgreSQL timing probe in an isolated order-container process."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from agentops_incident_commander.simulator.dependencies import (
    DependencyUnavailable,
    PgConnection,
    PgPool,
    PostgresOrderStore,
)

SERVICE = "agentops-development-postgres"
NAME = "postgres.read_probe"
CASES = ("normal", "occupied", "slow-query", "slow-release")


class ObservedPool:
    """Track transitions around the original acquire context without resetting the deadline."""

    def __init__(
        self,
        pool: PgPool,
        delay_release: bool = False,
        available: AbstractAsyncContextManager[PgConnection] | None = None,
    ) -> None:
        self.pool = pool
        self.delay_release = delay_release
        self.available = available

    def get_size(self) -> int:
        return self.pool.get_size()

    def get_idle_size(self) -> int:
        return self.pool.get_idle_size()

    async def close(self) -> None:
        await self.pool.close()

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[PgConnection]:
        span = trace.get_current_span()
        phase = "acquire"
        failure = None
        try:
            if self.available is not None:
                phase = "setup"
                await self.available.__aexit__(None, None, None)
                self.available = None
                phase = "acquire"
            async with self.pool.acquire() as connection:
                span.set_attribute("db.probe.acquired", True)
                phase = "execute"
                try:
                    yield connection
                except (asyncio.CancelledError, TimeoutError):
                    failure = phase
                    raise
                finally:
                    phase = "release"
                if self.delay_release:
                    await asyncio.sleep(2)
        except (asyncio.CancelledError, TimeoutError):
            span.set_attribute("db.probe.interrupted", failure or phase)
            span.set_attribute("db.probe.idle_after", self.get_idle_size())
            raise


async def run_case(tracer: trace.Tracer, case: str) -> str:
    if case not in CASES:
        raise ValueError("unknown case")
    store = PostgresOrderStore(tracer=tracer, exhaust_pool=True)
    try:
        pool = await store._get_pool()
        await store._activate_pool_exhaustion(pool)
        # Controls return one holder after the entry measurement.
        available = store._held_connections.pop() if case != "occupied" else None
        store._pool = ObservedPool(pool, case == "slow-release", available)
        store._timeout = 0.5

        async def operation(conn: PgConnection) -> None:
            if case == "slow-query":
                await conn.fetchval("SELECT pg_sleep(2)")
            else:
                await conn.fetchval("SELECT 1")

        with tracer.start_as_current_span(
            NAME, record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("db.probe.version", "1.0.0")
            span.set_attribute("db.probe.capacity", pool.get_max_size())  # type: ignore[attr-defined]
            span.set_attribute("db.probe.acquired", False)
            identity = format(span.get_span_context().trace_id, "032x")
            try:
                await store._with_connection(operation)
            except DependencyUnavailable as error:
                if not isinstance(error.__cause__, TimeoutError):
                    raise
                span.set_status(trace.Status(trace.StatusCode.ERROR))
                span.set_attribute("db.probe.outcome", "timeout")
            else:
                span.set_attribute("db.probe.outcome", "ok")
    finally:
        await asyncio.wait_for(store.close(), timeout=10)
    return identity


async def main() -> None:
    provider = TracerProvider(
        resource=Resource.create({"service.name": SERVICE}), shutdown_on_exit=False
    )
    provider.add_span_processor(
        SimpleSpanProcessor(
            OTLPSpanExporter(endpoint="http://otel-collector:4318/v1/traces", timeout=3)
        )
    )
    try:
        tracer = provider.get_tracer("agentops.development")
        print(
            json.dumps(
                {case: await asyncio.wait_for(run_case(tracer, case), timeout=25) for case in CASES}
            )
        )
    finally:
        provider.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
