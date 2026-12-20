"""Two independent read-only sources for a process-growth hypothesis."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from evaluation import resident_adapter
from evaluation.collect_recall_memory import acquire
from evaluation.memory_trace_adapter import MemoryTraceAdapter
from evaluation.recall_telemetry import nanos
from evaluation.resident_adapter import Resident, ResidentAdapter
from evaluation.resident_gate import evaluate_resident

from agentops_incident_commander.domain import (
    ActorId,
    CorrelationId,
    EvidenceGateOutcome,
    IncidentId,
    Principal,
    Role,
    TenantId,
    WorkflowRunId,
)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "case",
    [
        "growth",
        "restart",
        "pid",
        "namespace",
        "flat",
        "too-small",
        "skew",
        "reclaimed",
        "tampered",
        "unpaired",
        "no-trace",
    ],
)
async def test_resource_claim(tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    first = Resident(namespace=1, pid=7, started=12, anonymous_bytes=10240)
    delta = {"flat": 0, "too-small": 4095}.get(case, 4096)
    last = Resident(
        namespace=2 if case == "namespace" else 1,
        pid=8 if case == "pid" else 7,
        started=13 if case == "restart" else 12,
        anonymous_bytes=10240 + delta,
    )
    monkeypatch.setattr(resident_adapter, "_sample", Mock(side_effect=[first, last]))
    principal = Principal(ActorId("dev"), TenantId("local-evaluation"), frozenset({Role.OPERATOR}))
    journal: list[dict[str, Any]] = []
    args = (
        tmp_path,
        IncidentId("incident-1"),
        principal,
        "order",
        WorkflowRunId("wf"),
        CorrelationId("correlation"),
        journal.append,
    )
    store = await acquire(*args, "query_metrics", ResidentAdapter())
    start = datetime.now(UTC)
    if case == "skew":
        start -= timedelta(seconds=1)
    await asyncio.sleep(0.001)
    end = datetime.now(UTC)
    store = await acquire(*args, "query_metrics", ResidentAdapter(), store)

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            return httpx.Response(200, json={"traces": [{"traceID": "1"}]})
        spans = []
        for i in range(5):
            values = {
                "retained_bytes": 1024 * (i + 1),
                "retention_limit_bytes": 8192,
                "retention_allocations": i + 1,
                "retention_releases": 0,
            }
            if case == "reclaimed" and i >= 3:
                values["retained_bytes"] = 1024
            attrs: list[dict[str, Any]] = [
                {"key": "process.memory." + key, "value": {"intValue": str(v)}}
                for key, v in values.items()
            ]
            if i == 2 or (i == 3 and case != "unpaired"):
                attrs.extend(
                    [
                        {
                            "key": "process.memory.gc.phase",
                            "value": {"stringValue": "BEFORE" if i == 2 else "AFTER"},
                        },
                        {"key": "process.memory.gc.cycle", "value": {"intValue": "1"}},
                    ]
                )
            spans.append({"endTimeUnixNano": str(nanos(start) + i), "attributes": attrs})
        return httpx.Response(
            200,
            json={
                "batches": [
                    {
                        "resource": {
                            "attributes": [
                                {
                                    "key": "service.name",
                                    "value": {"stringValue": "agentops-simulator-order"},
                                }
                            ]
                        },
                        "scopeSpans": [{"spans": spans}],
                    }
                ]
            },
        )

    if case != "no-trace":
        store = await acquire(
            *args,
            "query_traces",
            MemoryTraceAdapter("query_traces", start, end, transport=httpx.MockTransport(serve)),
            store,
        )
    if case == "tampered":
        next(p for p in tmp_path.rglob("*") if p.is_file() and not p.suffix).write_bytes(b"changed")
    result = await evaluate_resident(store, principal)
    assert result.outcome == (
        EvidenceGateOutcome.PASS if case == "growth" else EvidenceGateOutcome.FAIL
    ), result.reasons
    assert len({event["call_id"] for event in journal}) == len(store.records)
