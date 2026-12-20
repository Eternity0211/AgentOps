"""Exercise acquisition with the real Gateway, filesystem and Gate, using HTTP fixtures."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.collect_recall_memory import collect_memory_evidence

from agentops_incident_commander.domain import (
    ActorId,
    EvidenceGateOutcome,
    IncidentId,
    Principal,
    Role,
    TenantId,
)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "variant",
    [
        "growth",
        "warmup",
        "wrong-service",
        "missing",
        "duplicate",
        "no-errors",
        "stale",
        "no-followup",
        "reversed",
        "subsecond",
    ],
)
async def test_gateway_memory_probe(tmp_path: Path, variant: str) -> None:
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=3)
    base = int(start.timestamp())
    journal: list[dict[str, Any]] = []
    reads = []

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        reads.append(request.url.path)
        if request.url.path == "/api/search":
            return httpx.Response(200, json={"traces": [{"traceID": "1"}]})
        if request.url.path.startswith("/api/traces/"):
            spans = []
            for i in range(6):
                fields = {
                    "retained_bytes": 10 * (i + 1),
                    "retention_limit_bytes": 100,
                    "retention_allocations": i + 1,
                    "retention_releases": 0,
                }
                if variant == "warmup" and i >= 3:
                    fields["retained_bytes"] = 10
                    fields["retention_releases"] = i
                if variant == "missing" and i == 1:
                    del fields["retention_releases"]
                if i in (2, 3):
                    fields["gc.cycle"] = 1
                attrs: list[dict[str, Any]] = [
                    {"key": "process.memory." + key, "value": {"intValue": str(v)}}
                    for key, v in fields.items()
                ]
                if i in (2, 3):
                    before = (i == 2) != (variant == "reversed")
                    attrs.append(
                        {
                            "key": "process.memory.gc.phase",
                            "value": {"stringValue": "BEFORE" if before else "AFTER"},
                        }
                    )
                if variant == "duplicate" and i == 4:
                    attrs.append(attrs[0])
                if variant == "no-followup" and i > 3:
                    break
                ns = (base + i * 20) * 10**9
                if variant == "subsecond" and i == 1:
                    ns = base * 10**9 + 1
                spans.append(
                    {"name": "GET /order", "endTimeUnixNano": str(ns), "attributes": attrs}
                )
            # A large unrelated attribute and unrelated spans must consume no memory budget.
            spans.append(
                {"attributes": [{"key": "untrusted", "value": {"stringValue": "x" * 15000}}]}
            )
            resource = "inventory" if variant == "wrong-service" else "order"
            return httpx.Response(
                200,
                json={
                    "batches": [
                        {
                            "resource": {
                                "attributes": [
                                    {
                                        "key": "service.name",
                                        "value": {"stringValue": "agentops-simulator-" + resource},
                                    }
                                ]
                            },
                            "scopeSpans": [{"spans": spans[::-1]}],
                        }
                    ]
                },
            )
        assert request.url.path == "/api/v1/query"
        assert "[39999ms]" in request.url.params["query"]
        assert float(request.url.params["time"]) == base + 100
        return httpx.Response(
            200,
            json={
                "data": {
                    "result": [
                        {
                            "metric": {"status": "200" if variant == "no-errors" else "503"},
                            "value": [base + (30 if variant == "stale" else 100), "1.4"],
                        }
                    ]
                }
            },
        )

    result = await collect_memory_evidence(
        tmp_path,
        IncidentId("incident-1"),
        Principal(ActorId("operator"), TenantId("tenant-1"), frozenset({Role.OPERATOR})),
        "order",
        start,
        start + timedelta(seconds=110),
        journal.append,
        transport=httpx.MockTransport(serve),
    )
    assert result.outcome == (
        EvidenceGateOutcome.PASS if variant in ("growth", "subsecond") else EvidenceGateOutcome.FAIL
    ), result.reasons
    calls = (
        1
        if variant in ("wrong-service", "missing", "duplicate", "no-followup", "warmup", "reversed")
        else 2
    )
    assert len(reads) == 2 + 3 * (calls - 1)
    assert len({e["call_id"] for e in journal[:-1]}) == calls
    assert len(result.evaluated_evidence_ids) == calls
    assert len(list(tmp_path.glob("evidence-records*.json"))) == calls

    artifacts = [
        json.loads(path.read_bytes())
        for path in tmp_path.rglob("*")
        if path.is_file() and not path.suffix
    ]
    provenance = next(
        json.loads(row["provenance"])
        for row in artifacts
        if json.loads(row["provenance"])["tool"] == "query_traces"
    )
    assert provenance["spans_scanned"] == (5 if variant == "no-followup" else 7)
    assert provenance["out_of_scope"] == (7 if variant == "wrong-service" else 1)
    assert provenance["dropped_records"] == 0
    assert journal[-1]["outcome"] == result.outcome.value
    assert journal[-1]["evidence_ids"] == [e.value for e in result.evaluated_evidence_ids]


@pytest.mark.anyio
async def test_timeout_retained_without_retry_or_decision(tmp_path: Path) -> None:
    from agentops_incident_commander.application import ToolGatewayError

    events: list[dict[str, Any]] = []
    reads = []

    def timeout(request: httpx.Request) -> httpx.Response:
        reads.append(request.url.path)
        raise httpx.ReadTimeout("timeout")

    now = datetime.now(UTC)
    with pytest.raises(ToolGatewayError):
        await collect_memory_evidence(
            tmp_path,
            IncidentId("incident-2"),
            Principal(ActorId("operator"), TenantId("tenant-1"), frozenset({Role.OPERATOR})),
            "order",
            now - timedelta(seconds=90),
            now,
            events.append,
            transport=httpx.MockTransport(timeout),
        )
    assert reads == ["/api/search"]
    assert len(events) >= 2 and all(e["kind"] == "tool-audit" for e in events)
    assert not list(tmp_path.glob("evidence-records*.json"))


@pytest.mark.anyio
@pytest.mark.parametrize("variant", ["overflow", "duplicate", "too-many", "ambiguous"])
async def test_projection_refuses_partial_or_replayed_input(tmp_path: Path, variant: str) -> None:
    from agentops_incident_commander.application import ToolGatewayError

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            ids = {"too-many": [str(i) for i in range(1, 10)], "duplicate": ["1", "01"]}.get(
                variant, ["1"]
            )
            return httpx.Response(200, json={"traces": [{"traceID": str(i)} for i in ids]})
        resource = {"key": "service.name", "value": {"stringValue": "agentops-simulator-order"}}
        attr = {
            "key": "process.memory.retained_bytes",
            "value": {"intValue": "1" * 13000 if variant == "overflow" else "1"},
        }
        return httpx.Response(
            200,
            json={
                "batches": [
                    {
                        "resource": {
                            "attributes": [resource] * (2 if variant == "ambiguous" else 1)
                        },
                        "scopeSpans": [{"spans": [{"attributes": [attr], "endTimeUnixNano": "1"}]}],
                    }
                ]
            },
        )

    now = datetime.now(UTC)
    events: list[dict[str, Any]] = []
    with pytest.raises(ToolGatewayError):
        await collect_memory_evidence(
            tmp_path,
            IncidentId("incident-3"),
            Principal(ActorId("operator"), TenantId("tenant-1"), frozenset({Role.OPERATOR})),
            "order",
            now - timedelta(minutes=1),
            now,
            events.append,
            transport=httpx.MockTransport(serve),
        )
    assert len(events) >= 2 and not list(tmp_path.glob("evidence-records*.json"))
