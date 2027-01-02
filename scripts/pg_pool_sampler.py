"""Independent pool gauge sampling in the disposable development checkout process."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar
from unittest.mock import patch

from opentelemetry import trace

from agentops_incident_commander.simulator.dependencies import PgConnection
from agentops_incident_commander.simulator.telemetry import SimulatorTelemetry, TelemetrySettings
from scripts import pg_checkout_probe as fixture
from scripts.pg_phase_probe import CASES, ObservedPool


class SampledStore(fixture.TrialStore):
    samples: ClassVar[dict[str, list[dict[str, Any]]]] = {}

    async def _with_connection[T](self, operation: Callable[[PgConnection], Awaitable[T]]) -> T:
        observed = await self._get_pool()
        if not isinstance(observed, ObservedPool):
            raise ValueError("expected isolated instrumented pool")
        pool = observed.pool
        context = trace.get_current_span().get_span_context()
        key = f"{context.trace_id:032x}"
        if key in self.samples:
            raise ValueError("duplicate save")
        rows: list[dict[str, Any]] = []
        self.samples[key] = rows

        async def monitor() -> None:
            for delay in (0.0, 0.1, 0.2):
                if delay:
                    await asyncio.sleep(delay)
                rows.append(
                    dict(
                        trace_id=key,
                        span_id=f"{context.span_id:016x}",
                        sample_ns=time.time_ns(),
                        size=pool.get_size(),
                        idle=pool.get_idle_size(),
                        capacity=pool.get_max_size(),  # type: ignore[attr-defined]
                    )
                )

        task = asyncio.create_task(monitor())
        try:
            return await super()._with_connection(operation)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def main() -> None:
    settings = TelemetrySettings.from_environment()
    gw = SimulatorTelemetry("phase-gateway", settings)
    order = SimulatorTelemetry("phase-order", settings)
    try:
        with patch.object(fixture, "TrialStore", SampledStore):
            results = {
                case: await asyncio.wait_for(fixture.trial(case, gw, order), timeout=25)
                for case in CASES
            }
        for row in results.values():
            row["samples"] = SampledStore.samples[str(row["trace"])]
    finally:
        await asyncio.gather(gw.shutdown(), order.shutdown())
    print(json.dumps(results))


if __name__ == "__main__":
    asyncio.run(main())
