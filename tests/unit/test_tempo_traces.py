"""Verify Tempo scope, detail integrity, and bounded provider I/O."""

import asyncio
from dataclasses import replace
from typing import Any

import httpx
import pytest

from agentops_incident_commander.application.tool_gateway import ToolAdapterContext
from agentops_incident_commander.domain import (
    ActorId,
    CausationId,
    CorrelationId,
    IncidentId,
    InvalidDomainValueError,
    TenantId,
    ToolCallId,
    WorkflowRunId,
)
from agentops_incident_commander.infrastructure.tempo_traces import (
    TempoQueryFailure,
    TempoTraceBackend,
)
from agentops_incident_commander.infrastructure.tool_adapters import TraceQuery, TraceStatusFilter

START = 1796266800000000000
TRACE = "a".zfill(32)
SPAN = "a".zfill(16)
QUERY = TraceQuery(
    "orders",
    "production",
    "2026-12-03T03:00:00+00:00",
    "2026-12-03T03:01:00+00:00",
    TraceStatusFilter.ERROR,
    1,
)


def _search(*ids: str) -> httpx.Response:
    return httpx.Response(200, json={"traces": [{"traceID": trace_id} for trace_id in ids]})


def _trace(
    *, resource: dict[str, str] | None = None, status: str = "COMPLETE", **span: Any
) -> httpx.Response:
    attributes = {
        "agentops.tenant": "tenant-a",
        "service.name": "orders",
        "deployment.environment": "production",
        "ignored": "private-resource-data",
        **(resource or {}),
    }
    return httpx.Response(
        200,
        json={
            "status": status,
            "message": "private-provider-data",
            "trace": {
                "batches": [
                    {
                        "resource": {
                            "attributes": [
                                {"key": key, "value": {"stringValue": value}}
                                for key, value in attributes.items()
                            ]
                        },
                        "scopeSpans": [
                            {
                                "spans": [
                                    {
                                        "traceId": TRACE,
                                        "spanId": SPAN,
                                        "name": "checkout",
                                        "startTimeUnixNano": str(START),
                                        "endTimeUnixNano": str(START + 1000),
                                        "status": {"code": "STATUS_CODE_ERROR"},
                                        **span,
                                    }
                                ]
                            }
                        ],
                    }
                ]
            },
        },
    )


def _backend(transport: httpx.AsyncBaseTransport, *, timeout: float = 3) -> TempoTraceBackend:
    return TempoTraceBackend(
        "https://tempo.example",
        TenantId("tenant-a"),
        "tempo-tenant-a",
        scopes=frozenset({("orders", "production")}),
        timeout_seconds=timeout,
        transport=transport,
    )


@pytest.mark.anyio
async def test_scopes_both_requests_and_marks_search_limit() -> None:
    paths: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.headers["X-Scope-OrgID"] == "tempo-tenant-a"
        paths.append(request.url.path)
        if request.url.path == "/api/search":
            assert request.url.params["q"] == (
                '{resource.service.name = "orders" && resource.deployment.environment = '
                '"production" && resource.agentops.tenant = "tenant-a" && status = error}'
            )
            assert request.url.params["limit"] == "2"
            return _search("B", "A")
        return _trace()

    result = await _backend(httpx.MockTransport(handle)).query_range(QUERY)
    assert paths == ["/api/search", f"/api/v2/traces/{TRACE}"]
    assert not result.complete_window and result.records_dropped == 0
    (span,) = result.spans
    assert span.trace_id == TRACE and span.span_id == SPAN and span.operation == "checkout"


@pytest.mark.anyio
@pytest.mark.parametrize("ids", [("../outside",), ("0",), ("A", TRACE), ("A", "B", "C")])
async def test_refuses_invalid_search_ids_before_detail(ids: tuple[str, ...]) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/search"
        return _search(*ids)

    with pytest.raises(TempoQueryFailure, match="TEMPO_INVALID_SEARCH"):
        await _backend(httpx.MockTransport(handle)).query_range(QUERY)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "detail",
    [
        _trace(resource={"agentops.tenant": "tenant-b"}),
        _trace(resource={"service.name": "unknown"}),
        _trace(resource={"deployment.environment": "staging"}),
        _trace(traceId="b".zfill(32)),
        _trace(spanId="wrong-length"),
        _trace(startTimeUnixNano=str(START + 999), endTimeUnixNano=str(START + 100)),
    ],
)
async def test_refuses_wrong_detail_scope_or_identity(detail: httpx.Response) -> None:
    transport = httpx.MockTransport(
        lambda request: _search("a") if request.url.path == "/api/search" else detail
    )
    with pytest.raises(TempoQueryFailure, match="TEMPO_INVALID_TRACE"):
        await _backend(transport).query_range(QUERY)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "detail", [_trace(status="PARTIAL"), _trace(startTimeUnixNano=str(START - 1000))]
)
async def test_drops_entire_trace_when_partial_or_outside_window(detail: httpx.Response) -> None:
    transport = httpx.MockTransport(
        lambda request: _search("a") if request.url.path == "/api/search" else detail
    )
    result = await _backend(transport).query_range(QUERY)
    assert not result.spans and not result.complete_window and result.records_dropped == 1


@pytest.mark.anyio
async def test_rejects_unbound_tenant_and_service_before_network() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        pytest.fail("an out-of-scope request reached Tempo")

    backend = _backend(httpx.MockTransport(handle))
    context = ToolAdapterContext(
        ToolCallId("trace-call"),
        IncidentId("trace-incident"),
        WorkflowRunId("trace-run"),
        ActorId("trace-operator"),
        TenantId("tenant-b"),
        CorrelationId("trace-correlation"),
        CausationId("trace-cause"),
    )
    with pytest.raises(InvalidDomainValueError, match="tenant scope"):
        await backend.tool_adapter().invoke(context, {})
    with pytest.raises(InvalidDomainValueError, match="deployment scope"):
        await backend.query_range(replace(QUERY, service="unknown"))


@pytest.mark.anyio
async def test_total_timeout_and_cancellation_cover_search_and_detail() -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            await asyncio.sleep(0.06)
            return _search("a")
        await asyncio.sleep(0.06)
        return _trace()

    transport = httpx.MockTransport(handle)
    with pytest.raises(TempoQueryFailure, match="TEMPO_TIMEOUT"):
        await _backend(transport, timeout=0.1).query_range(QUERY)
    pending = asyncio.create_task(_backend(transport).query_range(QUERY))
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
