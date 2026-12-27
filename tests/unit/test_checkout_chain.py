import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.recall_telemetry import nanos
from scripts.develop_checkout_chain import POLICY, WINDOWS, chain, collect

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
