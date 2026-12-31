"""Run inside a disposable simulator container. Record real allocation and RSS pairs."""

import json
import sys
import time
from pathlib import Path
from typing import Any

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agentops_incident_commander.simulator.memory_fault import BoundedMemoryRetention


def measure(case: str) -> list[dict[str, Any]]:
    if case not in ("growth", "release", "rebound"):
        raise ValueError("unknown control")
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("aligned-memory")
    allocator = BoundedMemoryRetention()
    rows = []
    try:
        for i in range(6):
            with tracer.start_as_current_span("allocation"):
                if i == 4 and case != "growth":
                    allocator.release(4 if case == "release" else 1)
                allocator.retain()
                if i == 4 and case == "rebound":
                    allocator.retain()
            span = exporter.get_finished_spans()[-1]
            sample_start = time.time_ns()
            (line,) = [
                s
                for s in Path("/proc/self/status").read_text().splitlines()
                if s.startswith("RssAnon:")
            ]
            sample_end = time.time_ns()
            _, amount, unit = line.split()
            if unit != "kB":
                raise ValueError("unknown RSS unit")
            rows.append(
                dict(
                    start=span.start_time,
                    end=span.end_time,
                    sample_start=sample_start,
                    sample_end=sample_end,
                    anonymous_bytes=int(amount) * 1024,
                    memory={
                        k.removeprefix("process.memory."): v
                        for k, v in (span.attributes or {}).items()
                    },
                )
            )
            time.sleep(0.05)
    finally:
        provider.shutdown()
    return rows


if __name__ == "__main__":
    print(json.dumps(measure(sys.argv[1])))
