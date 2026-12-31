import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.recall_telemetry import nanos
from scripts.common_checkout import checkout_path
from scripts.common_checkout import project as common_project
from scripts.develop_checkout_chain import POLICY, WINDOWS, chain, collect
from scripts.develop_dependency_intervals import reservation
from scripts.develop_http_intervals import Window
from scripts.early_checkout import OUTPUT, linked
from scripts.early_checkout import replay as replay_early

END = datetime(2026, 11, 1, tzinfo=UTC)
START = END - timedelta(seconds=52)


def encoded(n: int, size: int = 8) -> str:
    return base64.b64encode(n.to_bytes(size, "big")).decode()


def detail(number: int = 1, status: int = 500) -> dict[str, Any]:
    batches = []
    for i, service, route, code in [
        (1, "gateway", "/v1/checkout", 502),
        (2, "gateway", "/v1/orders", status),
        (3, "order", "/v1/orders", status),
    ]:
        attrs = [
            dict(key="http.route", value=dict(stringValue=route)),
            dict(key="http.response.status_code", value=dict(intValue=str(code))),
        ]
        span = dict(
            traceId=encoded(number, 16),
            spanId=encoded(i),
            name="POST " + route,
            kind="SPAN_KIND_SERVER",
            attributes=attrs,
            startTimeUnixNano=str(nanos(START) + i),
            endTimeUnixNano=str(nanos(END) - i),
        )
        if i != 1:
            span["parentSpanId"] = encoded(i - 1)
        if i == 2:
            attrs.append(dict(key="server.address", value=dict(stringValue="order")))
            span.update(name="POST order", kind="SPAN_KIND_CLIENT")
        batches.append(
            dict(
                resource=dict(
                    attributes=[
                        dict(
                            key="service.name",
                            value=dict(stringValue="agentops-simulator-" + service),
                        )
                    ]
                ),
                scopeSpans=[dict(spans=[span])],
            )
        )
    return dict(batches=batches)


def test_reject_unbound() -> None:
    for key, value in (
        ("parentSpanId", encoded(1)),
        ("traceId", encoded(2, 16)),
        ("spanId", encoded(1)),
        ("endTimeUnixNano", str(nanos(END))),
        ("name", "POST /other"),
    ):
        raw = detail()
        raw["batches"][-1]["scopeSpans"][0]["spans"][0][key] = value
        with pytest.raises(ValueError):
            chain(raw, f"{1:032x}", nanos(START), nanos(END))
    raw = detail()
    raw["batches"].pop()
    with pytest.raises(ValueError):
        chain(raw, f"{1:032x}", nanos(START), nanos(END))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("mixed", "count", "expected"), [(False, "3", True), (False, "0", False), (True, "3", False)]
)
async def test_verified_pair(tmp_path: Path, mixed: bool, count: str, expected: bool) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            return httpx.Response(200, json=dict(traces=[dict(traceID="1"), dict(traceID="2")]))
        if request.url.path.startswith("/api/traces/"):
            n = int(request.url.path[-1])
            return httpx.Response(200, json=detail(n, 502 if mixed and n == 2 else 500))
        assert request.url.path == "/api/v1/query"
        return httpx.Response(
            200,
            json=dict(
                status="success",
                data=dict(
                    resultType="vector",
                    result=[
                        dict(
                            metric=dict(route="/v1/orders", status="500"),
                            value=[END.timestamp(), count],
                        )
                    ],
                ),
            ),
        )

    transport = httpx.MockTransport(serve)
    result = await collect(tmp_path, START, END, transport)
    assert result["corroborated_order_500"] is expected
    audit = json.loads((tmp_path / "audit.json").read_bytes())
    assert len(set(audit["evidence_ids"])) == 2
    assert audit["result"] == result
    with pytest.raises(ValueError, match="fresh"):
        await collect(tmp_path, START, END, transport)


def test_local_aggregate() -> None:
    path = Path(__file__).resolve().parents[2] / "evaluation/recall_development/checkout-chain.json"
    rows = json.loads(path.read_bytes())["windows"]
    assert set(rows) == {name for name, _, _ in WINDOWS}
    for name, stamp, width in WINDOWS:
        row = rows[name]
        assert row["policy"] == POLICY
        assert datetime.fromisoformat(row["end"]) - datetime.fromisoformat(
            row["start"]
        ) == timedelta(seconds=width)
        assert stamp in row["end"]
        assert row["order_500_metric"] == row["corroborated_order_500"] == (name == "fault")
        assert len(row["sha256"]) == 3
    assert rows["fault"]["traces"] == [dict(gateway=502, order=500)] * 5
    assert rows["inventory"]["traces"] == [dict(gateway=502, order=502, inventory=409)]
    for name in ("baseline", "after"):
        assert rows[name]["traces"] == [dict(gateway=200, order=200, inventory=200, payment=200)]


def test_client_cannot_replace_order_server() -> None:
    raw = detail()
    server = raw["batches"][-1]["scopeSpans"][0]["spans"][0]
    server.update(kind="SPAN_KIND_CLIENT", name="POST order")
    server["attributes"].append(dict(key="server.address", value=dict(stringValue="order")))
    with pytest.raises(ValueError, match="invalid checkout span"):
        chain(raw, f"{1:032x}", nanos(START), nanos(END))


def test_reservation_link_requires_unique_nested_timeout() -> None:
    raw = detail(status=502)
    batches = raw["batches"]
    log = dict(
        dependency="redis",
        operation="reserve_inventory",
        result="error",
        trace_id=f"{1:032x}",
        span_id=f"{5:016x}",
        event_ns=nanos(END) - 6,
    )
    window = Window("inventory", START, END)
    for i, service in ((4, "order"), (5, "inventory"), (6, "inventory")):
        fields = {
            "http.route": dict(stringValue="/v1/reservations"),
            "http.response.status_code": dict(intValue="503"),
        }
        name = "POST /v1/reservations"
        if i == 4:
            name = "POST inventory"
            fields["server.address"] = dict(stringValue="inventory")
        if i == 6:
            name = "redis.reserve_inventory"
            fields = {
                "db.system.name": dict(stringValue="redis"),
                "db.operation.name": dict(stringValue="reserve_inventory"),
                "error.type": dict(stringValue="timeout"),
            }
        span = dict(
            traceId=encoded(1, 16),
            spanId=encoded(i),
            parentSpanId=encoded(i - 1),
            name=name,
            kind="SPAN_KIND_SERVER" if i == 5 else "SPAN_KIND_CLIENT",
            status=dict(code="STATUS_CODE_ERROR"),
            attributes=[dict(key=k, value=v) for k, v in fields.items()],
            startTimeUnixNano=str(nanos(START) + i),
            endTimeUnixNano=str(nanos(END) - i),
        )
        batches.append(
            dict(
                resource=dict(
                    attributes=[
                        dict(
                            key="service.name",
                            value=dict(stringValue="agentops-simulator-" + service),
                        )
                    ]
                ),
                scopeSpans=[dict(spans=[span])],
            )
        )
    assert reservation(window, log, raw) == "redis_timeout"
    args = (raw, str(log["trace_id"]), nanos(START), nanos(END))
    extended = checkout_path(*args)
    assert extended["order_span"] == f"{3:016x}"
    assert extended["order_start"] <= extended["order_end"]
    projected = common_project(*args)
    assert projected["redis_error"] == "timeout" and projected["inventory_span"] == log["span_id"]
    assert "correlation" not in json.dumps(projected)
    redis = batches[-1]["scopeSpans"][0]["spans"][0]
    redis["parentSpanId"] = encoded(3)
    with pytest.raises(ValueError, match="unbound Redis"):
        common_project(*args)
    redis["parentSpanId"] = encoded(5)
    order = batches[2]["scopeSpans"][0]["spans"][0]
    order["attributes"].append(dict(key="process.memory.retained_bytes", value=dict(intValue="12")))
    with pytest.raises(ValueError, match="partial"):
        common_project(*args)
    order["attributes"].pop()

    for changes in (
        dict(span_id=f"{4:016x}"),
        dict(trace_id=f"{2:032x}"),
        dict(event_ns=nanos(START)),
        dict(trace_id="../other"),
        dict(span_id=None),
    ):
        with pytest.raises(ValueError):
            reservation(window, {**log, **changes}, raw)
    calls = batches[-1]["scopeSpans"][0]["spans"]
    calls.append(dict(span, spanId=encoded(7)))
    with pytest.raises(ValueError):
        reservation(window, log, raw)
    calls.pop()
    calls[0]["attributes"].pop()
    with pytest.raises(ValueError):
        reservation(window, log, raw)
    calls.clear()
    with pytest.raises(ValueError):
        reservation(window, log, raw)


def test_transport_failure_is_opt_in_and_requires_overlapping_error() -> None:
    raw = detail(status=502)
    client = raw["batches"][1]["scopeSpans"][0]["spans"][0]
    server = raw["batches"][2]["scopeSpans"][0]["spans"][0]
    client["endTimeUnixNano"] = str(nanos(END) - 100)
    client["status"] = dict(code="STATUS_CODE_ERROR")
    client["attributes"][1] = dict(key="error.type", value=dict(stringValue="transport"))
    args = (raw, f"{1:032x}", nanos(START), nanos(END))
    with pytest.raises(ValueError):
        chain(*args)
    assert chain(*args, allow_transport=True) == {"gateway": 502, "order": 502}
    server["startTimeUnixNano"] = str(nanos(END) - 90)
    with pytest.raises(ValueError):
        chain(*args, allow_transport=True)
    server["startTimeUnixNano"] = str(nanos(START) + 3)
    client["status"] = {}
    with pytest.raises(ValueError):
        chain(*args, allow_transport=True)
    client["attributes"][1] = dict(key="http.response.status_code", value=dict(intValue=None))
    with pytest.raises(ValueError):
        chain(*args, allow_transport=True)


def test_early_order_evidence() -> None:
    left, right = nanos(START), nanos(END)
    traces = [checkout_path(detail(n), f"{n:032x}", left, right) for n in range(1, 7)]
    logs = [
        dict(
            route="/v1/orders",
            status="500",
            trace_id=t["trace_id"],
            span_id=t["order_span"],
            event_ns=left + 5,
        )
        for t in traces
    ]
    metric = [dict(route="/v1/orders", status="500", evaluated_ns=right + 20)]
    assert linked(metric, logs[::-1], traces, left, right, right + 20)
    for change in (
        dict(event_ns=left),
        dict(span_id="0" * 16),
        dict(trace_id=logs[1]["trace_id"]),
        dict(status="502"),
        dict(route="/other"),
    ):
        assert not linked(
            metric, [{**logs[0], **change}, *logs[1:]], traces, left, right, right + 20
        )
    assert not linked(metric, logs, traces[:-1], left, right, right + 20)
    assert not linked(metric, logs, traces, left, right, right)
    assert not linked([], logs, traces, left, right, right + 20)
    for status in (200, 502, 503):
        with pytest.raises(ValueError):
            checkout_path(detail(status=status), f"{1:032x}", left, right)
    raw = detail()
    raw["batches"].pop()
    with pytest.raises(ValueError):
        checkout_path(raw, f"{1:032x}", left, right)
    raw = detail()
    raw["batches"][-1]["scopeSpans"][0]["spans"][0]["attributes"].append(
        dict(key="process.memory.retained_bytes", value=dict(intValue="1"))
    )
    with pytest.raises(ValueError, match="competing"):
        checkout_path(raw, f"{1:032x}", left, right)


def test_early_published() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    assert set(windows) == {"baseline", "order"}
    assert windows["baseline"]["decision"]["disposition"] == "HUMAN_HANDOFF"
    assert windows["baseline"]["order_errors"] == windows["baseline"]["order_500_traces"] == 0
    fault = windows["order"]
    assert fault["error_metric"] and fault["order_errors"] == fault["order_500_traces"] == 6
    assert fault["decision"]["gate"]["outcome"] == "PASS"
    assert fault["decision"]["gate"]["resolved"] == 3


@pytest.mark.anyio
async def test_early_private() -> None:
    base = Path("artifacts/common-checkout/80aeb016ef8c4a98b999ef08e9d4afed")
    if not base.exists():
        pytest.skip("private checkout archive unavailable")
    assert await replay_early(base) == json.loads(OUTPUT.read_bytes())


def test_late_payment_requires_explicit_transport_failure() -> None:
    raw = detail(status=502)
    end = nanos(END)
    for i, service in ((4, "order"), (5, "payment")):
        fields = {"http.route": dict(stringValue="/v1/authorizations")}
        if i == 4:
            fields.update(
                {
                    "server.address": dict(stringValue="payment"),
                    "error.type": dict(stringValue="transport"),
                }
            )
        else:
            fields["http.response.status_code"] = dict(intValue="200")
        span: dict[str, Any] = dict(
            traceId=encoded(1, 16),
            spanId=encoded(i),
            parentSpanId=encoded(i - 1),
            name="POST payment" if i == 4 else "POST /v1/authorizations",
            kind="SPAN_KIND_CLIENT" if i == 4 else "SPAN_KIND_SERVER",
            attributes=[dict(key=k, value=v) for k, v in fields.items()],
            startTimeUnixNano=str(nanos(START) + i),
            endTimeUnixNano=str(end - 8 if i == 4 else end - 1),
        )
        if i == 4:
            span["status"] = dict(code="STATUS_CODE_ERROR")
        raw["batches"].append(
            dict(
                resource=dict(
                    attributes=[
                        dict(
                            key="service.name",
                            value=dict(stringValue="agentops-simulator-" + service),
                        )
                    ]
                ),
                scopeSpans=[dict(spans=[span])],
            )
        )
    args = (raw, f"{1:032x}", nanos(START), end)
    with pytest.raises(ValueError):
        chain(*args, allow_transport=True)
    assert chain(*args, allow_transport=True, allow_late_payment=True)["payment"] == 200
    span["endTimeUnixNano"] = str(end - 8)
    with pytest.raises(ValueError, match="inconsistent transport"):
        chain(*args, allow_transport=True, allow_late_payment=True)
