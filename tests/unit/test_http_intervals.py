import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from evaluation.autonomous_diagnosis import JournalAudit
from evaluation.live_gateway import VERSION, local_definitions
from evaluation.recall_telemetry import nanos
from scripts.develop_http_intervals import IntervalAdapter, Window, overlaps, project

from agentops_incident_commander.application import ToolCallRequest, ToolGateway
from agentops_incident_commander.domain import (
    ActorId,
    CausationId,
    CorrelationId,
    IncidentId,
    Principal,
    Role,
    TenantId,
    ToolCallId,
    ToolRegistry,
    WorkflowRunId,
)

END = datetime(2026, 11, 9, 4, 0, 0, 123000, tzinfo=UTC)
METRIC = Window("order", END - timedelta(seconds=30), END)
LOG = Window("order", END - timedelta(seconds=45), END + timedelta(seconds=15))


def vector() -> dict[str, Any]:
    return dict(
        status="success",
        data=dict(
            resultType="vector",
            result=[
                dict(metric=dict(route="/v1/orders", status="503"), value=[END.timestamp(), "3"])
            ],
        ),
    )


def streams(ns: int) -> dict[str, Any]:
    attrs = dict(
        http_route="/v1/orders", http_response_status_code="503", event_observed_at="untrusted"
    )
    return dict(
        status="success",
        data=dict(
            resultType="streams",
            result=[
                dict(
                    stream=dict(service_name="agentops-simulator-order"),
                    values=[[str(ns), "http_request", attrs]],
                )
            ],
        ),
    )


async def read(window: Window, source: str, body: dict[str, Any] | None) -> dict[str, Any]:
    def serve(request: httpx.Request) -> httpx.Response:
        url, params = window.request(source)
        assert request.method == "GET" and request.url == httpx.URL(url, params=params)
        return httpx.Response(200, json=body)

    tool = "query_" + source
    adapter = IntervalAdapter(
        tool,
        window.start,
        window.end,
        transport=httpx.MockTransport(serve) if body is not None else None,
    )
    definition = next(d for d in local_definitions() if d.name == tool)
    audit: list[dict[str, Any]] = []
    gateway = ToolGateway(
        ToolRegistry((definition,)),
        {definition.identity: adapter},
        JournalAudit(audit.append),
        audit_id_factory=lambda: "audit-" + uuid4().hex,
    )
    principal = Principal(ActorId("dev"), TenantId("local-evaluation"), frozenset({Role.OPERATOR}))
    result = await gateway.invoke_diagnosis(
        ToolCallRequest(
            ToolCallId("call-" + uuid4().hex),
            tool,
            VERSION,
            IncidentId("incident-1"),
            WorkflowRunId("wf"),
            principal,
            CorrelationId("corr"),
            CausationId("wf"),
            json.dumps(dict(service=window.service), separators=(",", ":")),
        )
    )
    assert len(audit) >= 2
    return dict(result.result())


@pytest.mark.anyio
async def test_gateway_alignment() -> None:
    metric = await read(METRIC, "metrics", vector())
    assert "30000ms" in json.loads(metric["provenance"])["requests"][0]["parameters"]["query"]
    for ns, expected in (
        (nanos(METRIC.start), False),
        (nanos(METRIC.start) + 1, True),
        (nanos(END) - 987654321, True),
        (nanos(END), True),
        (nanos(END) + 1, False),
    ):
        logs = await read(LOG, "logs", streams(ns))
        assert "untrusted" not in logs["summary"]
        assert overlaps(metric, logs, METRIC, LOG) == expected
    with pytest.raises(ValueError, match="provenance"):
        overlaps(metric, dict(logs, summary="[]", records_seen=0), METRIC, LOG)
    spec = json.loads(logs["provenance"])
    spec["requests"][0]["parameters"]["start"] = "0"
    with pytest.raises(ValueError, match="provenance"):
        overlaps(metric, dict(logs, provenance=json.dumps(spec)), METRIC, LOG)
    for name, value in (("http_route", "/healthz"), ("http_response_status_code", "500")):
        body = streams(nanos(END))
        body["data"]["result"][0]["values"][0][2][name] = value
        assert not overlaps(metric, await read(LOG, "logs", body), METRIC, LOG)


def test_invalid_provenance() -> None:
    for stamp in (nanos(LOG.start) - 1, nanos(LOG.end)):
        with pytest.raises(ValueError):
            project(LOG, "logs", streams(stamp))
    for key, value in (("service_name", "other"), ("http_route", "/override")):
        body = streams(nanos(END))
        body["data"]["result"][0]["stream"][key] = value
        with pytest.raises(ValueError):
            project(LOG, "logs", body)
    body = streams(nanos(END))
    body["data"]["result"][0]["values"] *= 40
    with pytest.raises(ValueError, match="limit"):
        project(LOG, "logs", body)
    for invalid_stamp in (END.timestamp() - 1, True, "untrusted"):
        body = vector()
        body["data"]["result"][0]["value"][0] = invalid_stamp
        with pytest.raises(ValueError):
            project(METRIC, "metrics", body)
    with pytest.raises(ValueError):
        Window("order", METRIC.start, END + timedelta(microseconds=1)).request("metrics")


@pytest.mark.anyio
async def test_no_cross_service_or_non_error_match() -> None:
    logs = await read(LOG, "logs", streams(nanos(END)))
    foreign = Window("payment", METRIC.start, METRIC.end)
    assert not overlaps(await read(foreign, "metrics", vector()), logs, foreign, LOG)
    body = vector()
    body["data"]["result"][0]["value"][1] = "0"
    assert not overlaps(await read(METRIC, "metrics", body), logs, METRIC, LOG)
    with pytest.raises(ValueError):
        project(LOG, "logs", dict(streams(nanos(END)), warnings=["partial"]))
    spoof = streams(nanos(END))
    spoof["data"]["result"][0]["values"][0][0] = "missing"
    with pytest.raises(ValueError):
        project(LOG, "logs", spoof)


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("AGENTOPS_INTERVAL_SMOKE") != "1", reason="requires local telemetry"
)
async def test_local_http_intervals() -> None:
    end = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=15)
    for service in ("gateway", "order", "inventory", "payment"):
        mw = Window(service, end - timedelta(seconds=30), end)
        lw = Window(service, end - timedelta(seconds=45), end + timedelta(seconds=5))
        metrics = await read(mw, "metrics", None)
        logs = await read(lw, "logs", None)
        matched = overlaps(metrics, logs, mw, lw)
        counts = [json.loads(r["provenance"])["scanned"] for r in (metrics, logs)]
        print(service, end.isoformat(), counts, matched)
        assert min(counts) > 0
