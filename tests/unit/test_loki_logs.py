"""Loki preserves the tenant and query bounds across the HTTP boundary."""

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
from agentops_incident_commander.infrastructure.loki_logs import LokiLogBackend, LokiQueryFailure
from agentops_incident_commander.infrastructure.tool_adapters import LogQuery, LogSeverity

START = 1796266800000000000
SCOPE = {"tenant": "tenant-a", "service": "orders", "environment": "production"}
QUERY = LogQuery(
    "orders",
    "production",
    "2026-12-03T03:00:00+00:00",
    "2026-12-03T03:01:00+00:00",
    LogSeverity.ERROR,
    'quoted " text\\',
    1,
)


def _stream(timestamp: int, **labels: str) -> dict[str, Any]:
    return {
        "stream": {**SCOPE, "severity": "ERROR", "private_label": "discarded", **labels},
        "values": [[str(timestamp), QUERY.contains, {"ignored": "metadata"}]],
    }


def _reply(*streams: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200, json={"status": "success", "data": {"resultType": "streams", "result": streams}}
    )


def _backend(transport: httpx.AsyncBaseTransport, *, timeout_seconds: float = 3) -> LokiLogBackend:
    return LokiLogBackend(
        "https://loki.example",
        TenantId("tenant-a"),
        "loki-tenant-a",
        scopes=frozenset({("orders", "production")}),
        timeout_seconds=timeout_seconds,
        transport=transport,
    )


@pytest.mark.anyio
async def test_queries_one_tenant_with_escaped_literal_and_reports_truncation() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == "/loki/api/v1/query_range"
        assert request.headers["X-Scope-OrgID"] == "loki-tenant-a"
        assert request.url.params["query"] == (
            '{environment="production",service="orders",tenant="tenant-a",'
            'severity=~"ERROR|CRITICAL"} |= "quoted \\" text\\\\"'
        )
        assert request.url.params["start"] == str(START)
        assert request.url.params["limit"] == "2"
        return _reply(_stream(START + 1000, severity="CRITICAL"), _stream(START))

    result = await _backend(httpx.MockTransport(handle)).query_range(QUERY)
    assert not result.complete_window and result.records_dropped == 1
    (record,) = result.records
    assert record.observed_at.isoformat() == QUERY.start
    assert record.severity is LogSeverity.ERROR
    assert dict(record.labels) == {"service": "orders", "environment": "production"}


@pytest.mark.anyio
async def test_rejects_other_tenant_service_and_invalid_window_before_network() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        pytest.fail("an out-of-scope request reached Loki")

    backend = _backend(httpx.MockTransport(handle))
    context = ToolAdapterContext(
        ToolCallId("log-call"),
        IncidentId("log-incident"),
        WorkflowRunId("log-run"),
        ActorId("log-operator"),
        TenantId("tenant-b"),
        CorrelationId("log-correlation"),
        CausationId("log-cause"),
    )
    with pytest.raises(InvalidDomainValueError, match="tenant scope"):
        await backend.tool_adapter().invoke(context, {})
    for query in (replace(QUERY, service="payments"), replace(QUERY, end=QUERY.start)):
        with pytest.raises(InvalidDomainValueError):
            await backend.query_range(query)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "streams",
    [
        (_stream(START, tenant="tenant-b"),),
        (_stream(START, service="payments"),),
        (_stream(START, severity="INFO"),),
        (_stream(START + 60_000_000_000),),
        (_stream(START), _stream(START + 1000), _stream(START + 2000)),
    ],
)
async def test_malformed_or_out_of_scope_results_fail_closed(streams: Any) -> None:
    with pytest.raises(LokiQueryFailure, match="LOKI_INVALID_STREAMS"):
        await _backend(httpx.MockTransport(lambda _: _reply(*streams))).query_range(QUERY)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(302, headers={"Location": "https://elsewhere.example"}), "REJECTED"),
        (httpx.Response(200, content=b"a" * (4 * 1024 * 1024 + 1)), "LIMIT"),
    ],
)
async def test_rejects_redirects_and_unbounded_payloads(
    response: httpx.Response, code: str
) -> None:
    with pytest.raises(LokiQueryFailure, match=f"LOKI_RESPONSE_{code}"):
        await _backend(httpx.MockTransport(lambda _: response)).query_range(QUERY)


@pytest.mark.anyio
async def test_loki_timeout_and_cancellation_have_distinct_outcomes() -> None:
    started = asyncio.Event()

    async def handle(_: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("the pending read should have been cancelled")

    transport = httpx.MockTransport(handle)
    with pytest.raises(LokiQueryFailure, match="LOKI_TIMEOUT"):
        await _backend(transport, timeout_seconds=0.1).query_range(QUERY)

    started.clear()
    async with asyncio.timeout(3):
        pending = asyncio.create_task(_backend(transport).query_range(QUERY))
        await started.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
