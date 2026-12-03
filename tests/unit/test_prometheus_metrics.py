"""The production metrics backend only reads authorized, bounded series."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agentops_incident_commander.application.tool_gateway import (
    ToolCallRequest,
    ToolGateway,
    ToolGatewayError,
)
from agentops_incident_commander.domain import (
    ActorId,
    AuditEvent,
    CausationId,
    CorrelationId,
    IncidentId,
    InvalidDomainValueError,
    Principal,
    Role,
    TenantId,
    ToolCallId,
    ToolRegistry,
    WorkflowRunId,
)
from agentops_incident_commander.infrastructure.prometheus_metrics import (
    PrometheusMetricBackend,
    PrometheusQueryFailure,
)
from agentops_incident_commander.infrastructure.tool_adapters import (
    MetricName,
    MetricQuery,
    query_metrics_definition,
)

NOW = datetime(2026, 12, 3, 3, tzinfo=UTC)
QUERY = MetricQuery(
    MetricName.HTTP_ERROR_RATE,
    "orders",
    "production",
    NOW.isoformat(),
    (NOW + timedelta(seconds=1)).isoformat(),
    1,
)
LABELS = {
    "__name__": QUERY.metric.value,
    "tenant": "tenant-a",
    "service": "orders",
    "environment": "production",
}


def _matrix(**changes: Any) -> dict[str, Any]:
    result = {
        "metric": LABELS,
        "values": [[int(NOW.timestamp()), "0.5"], [int(NOW.timestamp()) + 1, "0.6"]],
    }
    result.update(changes)
    return {"status": "success", "data": {"resultType": "matrix", "result": [result]}}


def _backend(transport: httpx.AsyncBaseTransport, *, timeout: float = 1) -> PrometheusMetricBackend:
    return PrometheusMetricBackend(
        "https://prometheus.example.test:9443",
        TenantId("tenant-a"),
        scopes=frozenset({("orders", "production")}),
        bearer_token=SecretStr("fixture-key"),
        timeout_seconds=timeout,
        transport=transport,
    )


@pytest.mark.anyio
async def test_prometheus_reads_one_fixed_series_through_the_tool_gateway() -> None:
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_matrix())

    events: list[AuditEvent] = []

    class Audit:
        async def append(self, event: AuditEvent) -> object:
            events.append(event)
            return None

    tool = query_metrics_definition()
    backend = _backend(httpx.MockTransport(respond))
    ids = count(1)
    gateway = ToolGateway(
        ToolRegistry((tool,)),
        {tool.identity: backend.tool_adapter()},
        Audit(),
        audit_id_factory=lambda: f"prometheus-audit-{next(ids)}",
    )

    def call(tenant: str, service: str = "orders") -> ToolCallRequest:
        return ToolCallRequest.from_mapping(
            call_id=ToolCallId(f"prometheus-{tenant}-{service}"),
            tool_name=tool.name,
            tool_version=tool.semantic_version,
            incident_id=IncidentId("incident-metrics"),
            workflow_run_id=WorkflowRunId("workflow-metrics"),
            principal=Principal(
                ActorId("metrics-viewer"), TenantId(tenant), frozenset({Role.VIEWER})
            ),
            correlation_id=CorrelationId("metrics-correlation"),
            causation_id=CausationId("metrics-cause"),
            arguments={
                "metric": QUERY.metric.value,
                "service": service,
                "environment": "production",
                "start": QUERY.start,
                "end": QUERY.end,
                "step_seconds": 1,
            },
        )

    result = await gateway.invoke_diagnosis(call("tenant-a"))
    assert result.result()["complete_window"] is True and len(events) == 2
    for tenant, service in (("tenant-b", "orders"), ("tenant-a", "payments")):
        with pytest.raises(ToolGatewayError, match="tool adapter failed") as caught:
            await gateway.invoke_diagnosis(call(tenant, service))
        assert caught.value.code == "TOOL_ADAPTER_FAILED" and caught.value.attempts == 1
    (request,) = calls
    assert request.method == "GET" and request.url.path == "/api/v1/query_range"
    assert request.headers["Authorization"] == "Bearer fixture-key"
    assert (
        request.url.params["query"]
        == 'http_request_error_rate{environment="production",service="orders",tenant="tenant-a"}'
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "matrix",
    [
        _matrix(metric={**LABELS, "tenant": "other"}),
        _matrix(values=[[int(NOW.timestamp()), "NaN"]]),
        _matrix(values=[[int(NOW.timestamp()) + 2, "1"]]),
        _matrix(values=[[int(NOW.timestamp()) + 0.25, "1"]]),
        _matrix(histograms=[[int(NOW.timestamp()), {}]]),
    ],
)
async def test_prometheus_refuses_wrong_scope_or_unaligned_samples(matrix: dict[str, Any]) -> None:
    backend = _backend(httpx.MockTransport(lambda _: httpx.Response(200, json=matrix)))
    with pytest.raises(PrometheusQueryFailure, match="PROMETHEUS_INVALID_MATRIX"):
        await backend.query_range(QUERY)


@pytest.mark.anyio
async def test_prometheus_marks_partial_windows_and_rejects_large_windows() -> None:
    result = _matrix(values=[[int(NOW.timestamp()), "0.5"]])
    result["warnings"] = ["private fixture warning"]
    backend = _backend(httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
    actual = await backend.query_range(QUERY)
    assert not actual.complete_window and actual.records_dropped == 1
    assert actual.samples[0].labels == (("environment", "production"), ("service", "orders"))
    with pytest.raises(InvalidDomainValueError, match="sample budget"):
        await backend.query_range(replace(QUERY, end=(NOW + timedelta(hours=1)).isoformat()))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (
            httpx.Response(302, headers={"Location": "https://external.example.test"}),
            "PROMETHEUS_RESPONSE_REJECTED",
        ),
        (httpx.Response(200, content=b"x" * (256 * 1024 + 1)), "PROMETHEUS_RESPONSE_LIMIT"),
    ],
)
async def test_prometheus_refuses_redirects_and_oversized_replies(
    reply: httpx.Response, code: str
) -> None:
    backend = _backend(httpx.MockTransport(lambda _: reply))
    with pytest.raises(PrometheusQueryFailure, match=code):
        await backend.query_range(QUERY)


@pytest.mark.anyio
async def test_prometheus_applies_wall_timeout_and_propagates_cancellation() -> None:
    entered = asyncio.Event()

    async def blocked(_: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("request should be interrupted")

    transport = httpx.MockTransport(blocked)
    with pytest.raises(PrometheusQueryFailure, match="PROMETHEUS_TIMEOUT"):
        await _backend(transport, timeout=0.1).query_range(QUERY)
    entered.clear()
    pending = asyncio.create_task(_backend(transport).query_range(QUERY))
    await asyncio.wait_for(entered.wait(), timeout=1)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
