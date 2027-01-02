"""Isolated checkout fixture using the simulator HTTP handlers and a rollback-only save."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from uuid import uuid4

import httpx
from opentelemetry import trace

from agentops_incident_commander.simulator.app import HttpxServiceCaller, create_app
from agentops_incident_commander.simulator.dependencies import (
    DependencyUnavailable,
    PgConnection,
    PgPool,
    PostgresOrderStore,
)
from agentops_incident_commander.simulator.telemetry import SimulatorTelemetry, TelemetrySettings
from scripts.pg_phase_probe import CASES, ObservedPool


class TrialStore(PostgresOrderStore):
    slow_insert = False

    async def _acquire_and_run[T](
        self, pool: PgPool, operation: Callable[[PgConnection], Awaitable[T]]
    ) -> T:
        async def isolated(connection: PgConnection) -> T:
            await connection.execute("BEGIN")
            try:
                value = await operation(connection)
                trace.get_current_span().set_attribute("db.probe.insert", True)
                if self.slow_insert:
                    await connection.fetchval("SELECT pg_sleep(2)")
                return value
            finally:
                await connection.execute("ROLLBACK")

        return await super()._acquire_and_run(pool, isolated)

    async def _with_connection[T](self, operation: Callable[[PgConnection], Awaitable[T]]) -> T:
        span = trace.get_current_span()
        span.set_attribute("db.probe.version", "1.0.0")
        span.set_attribute("db.probe.capacity", self._pool_max_size)
        span.set_attribute("db.probe.acquired", False)
        span.set_attribute("db.probe.insert", False)
        try:
            value = await super()._with_connection(operation)
        except DependencyUnavailable as error:
            if isinstance(error.__cause__, TimeoutError):
                span.set_attribute("db.probe.outcome", "timeout")
            raise
        span.set_attribute("db.probe.outcome", "ok")
        return value


class Caller(HttpxServiceCaller):
    key = ""

    async def post(
        self, service: str, path: str, payload: dict[str, object], correlation_id: str
    ) -> dict[str, object]:
        self.key = format(trace.get_current_span().get_span_context().trace_id, "032x")
        return await super().post(service, path, payload, correlation_id)


async def trial(case: str, gw: SimulatorTelemetry, order: SimulatorTelemetry) -> dict[str, object]:
    order_id = "evaluation-" + uuid4().hex[:16]
    store = TrialStore(telemetry=order, exhaust_pool=True)
    try:
        pool = await store._get_pool()
        await store._activate_pool_exhaustion(pool)
        available = store._held_connections.pop() if case != "occupied" else None
        store._pool = ObservedPool(pool, case == "slow-release", available)
        store._timeout = 0.5
        store.slow_insert = case == "slow-query"
        service = create_app("order", order_store=store, telemetry=order)
        caller = Caller(
            {"order": "http://order"}, transport=httpx.ASGITransport(app=service), telemetry=gw
        )
        gateway = create_app("gateway", caller=caller, telemetry=gw)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gateway),
            base_url="http://gateway",
            timeout=8,
            trust_env=False,
        ) as client:
            response = await client.post(
                "/v1/checkout",
                json=dict(
                    order_id=order_id,
                    items=[dict(sku="interval-" + uuid4().hex[:12], quantity=1)],
                    amount_minor=500,
                    currency="USD",
                ),
            )
        await store._release_held_connections()
        async with pool.acquire() as check:
            if (
                await check.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM simulator_orders WHERE order_id=$1)", order_id
                )
                is not False
            ):
                raise ValueError("trial order persisted")
        return dict(trace=caller.key, status=response.status_code, absent=True)
    finally:
        await asyncio.wait_for(store.close(), timeout=10)


async def main() -> None:
    settings = TelemetrySettings.from_environment()
    gw = SimulatorTelemetry("phase-gateway", settings)
    order = SimulatorTelemetry("phase-order", settings)
    try:
        results = {
            case: await asyncio.wait_for(trial(case, gw, order), timeout=25) for case in CASES
        }
    finally:
        await asyncio.gather(gw.shutdown(), order.shutdown())
    print(json.dumps(results))


if __name__ == "__main__":
    asyncio.run(main())
