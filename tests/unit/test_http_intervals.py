import asyncio
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from evaluation.autonomous_diagnosis import JournalAudit
from evaluation.live_gateway import VERSION, LocalReadAdapter, local_definitions
from evaluation.recall_telemetry import nanos
from evaluation.run_live_diagnosis import checkout, wait_target
from scripts import develop_dependency_intervals as dep
from scripts.develop_http_intervals import IntervalAdapter, Window, overlaps, project

from agentops_incident_commander import faults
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


async def read(
    window: Window, source: str, body: dict[str, Any] | None, *, dependency: bool = False
) -> dict[str, Any]:
    def serve(request: httpx.Request) -> httpx.Response:
        url, params = dep.request(window, source) if dependency else window.request(source)
        assert request.method == "GET" and request.url == httpx.URL(url, params=params)
        return httpx.Response(200, json=body)

    tool = "query_" + source
    adapter = (dep.DependencyAdapter if dependency else IntervalAdapter)(
        tool,
        window.start,
        window.end,
        transport=httpx.MockTransport(serve) if body is not None else None,
    )
    return await invoke(window, adapter)


async def invoke(window: Window, adapter: LocalReadAdapter) -> dict[str, Any]:
    tool = adapter.tool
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
        assert overlaps(metric, logs, METRIC, LOG, expected=("/v1/orders", "503")) == expected
        assert not overlaps(metric, logs, METRIC, LOG, expected=("/v1/orders", "500"))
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


ROOT = Path(__file__).resolve().parents[2]


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], cwd=ROOT, timeout=15, text=True).strip()


def baseline_container(service: str = "order") -> str:
    base = ("compose", "-f", "compose.yaml", "--profile", "simulator", "--profile", "observability")
    cid = docker(*base, "ps", "-q", service)
    label = docker(
        "inspect", "--format", '{{ index .Config.Labels "com.docker.compose.config-hash" }}', cid
    )
    if not label or docker(*base, "config", "--hash", service) != service + " " + label:
        raise ValueError(f"{service} configuration drift")
    image = docker("inspect", "--format", "{{.Image}}", cid)
    if docker("image", "inspect", "--format", "{{.Id}}", "agentops-simulator:local") != image:
        raise ValueError(f"{service} image drift")
    return label


async def verify_phase(end: datetime, fault: bool) -> None:
    for service, route, status in (
        ("order", "/v1/orders", "500"),
        ("gateway", "/v1/checkout", "502"),
    ):
        mw = Window(service, end - timedelta(seconds=52), end)
        lw = Window(service, end - timedelta(seconds=54), end)
        metrics = await read(mw, "metrics", None)
        logs = await read(lw, "logs", None)
        counts = [json.loads(r["provenance"])["scanned"] for r in (metrics, logs)]
        assert min(counts) > 0
        matched = overlaps(metrics, logs, mw, lw, expected=(route, status) if fault else None)
        print(
            end.isoformat(),
            service,
            counts,
            metrics["records_seen"],
            logs["records_seen"],
            matched,
            flush=True,
        )
        assert matched == fault
        for output in (metrics, logs):
            rows = json.loads(output["summary"])
            if fault:
                assert any(row["route"] == route and row["status"] == status for row in rows)
            else:
                assert not rows


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("AGENTOPS_INTERVAL_FAULT") != "local-http-500",
    reason="opt-in Compose simulator mutation",
)
async def test_local_http_fault() -> None:
    if os.environ.get("DOCKER_HOST") or docker("context", "show") != "desktop-linux":
        pytest.fail("requires local Docker Desktop")
    if docker("compose", "-f", "compose.yaml", "port", "gateway", "8000") != "127.0.0.1:8080":
        pytest.fail("unexpected gateway address")
    state = ROOT / faults.RUNTIME_DIRECTORY / faults.STATE_FILENAME
    assert not state.exists()
    label = baseline_container()
    env = dict(os.environ)
    run_id = faults.new_run_id()
    sku = "interval-" + uuid4().hex[:12]

    def redirect(request: httpx.Request) -> None:
        if request.url.host != "127.0.0.1" or request.url.path != "/v1/checkout":
            raise ValueError("unexpected checkout")
        request.url = request.url.copy_with(port=8080)

    with httpx.Client(timeout=10, trust_env=False, event_hooks={"request": [redirect]}) as client:
        assert checkout(client, sku=sku)["status"] == 200
        await asyncio.sleep(59)
        await verify_phase(datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=3), False)
        try:
            applied = faults.inject("http-500", root=ROOT, environment=env, run_id=run_id)
            assert applied == 0
            wait_target("order", env)
            assert checkout(client, sku=sku)["status"] == 502
            # Give the new series a first scrape before incrementing it.
            await asyncio.sleep(23)
            for _ in range(4):
                assert checkout(client, sku=sku)["status"] == 502
            await asyncio.sleep(23)
            end = datetime.now(UTC).replace(microsecond=0)
        finally:
            if (
                state.exists()
                and faults.FaultState.from_json(state.read_text(encoding="utf-8")).run_id == run_id
            ):
                cleaned = faults.clean(root=ROOT, environment=env, run_id=run_id)
                assert cleaned == 0
        wait_target("order", env)
        assert not state.exists() and baseline_container() == label
        assert checkout(client, sku=sku)["status"] == 200
        print("Baseline restored", flush=True)
        await asyncio.sleep(7)
        await verify_phase(end, True)
        await asyncio.sleep(53)
        assert checkout(client, sku=sku)["status"] == 200
        await verify_phase(datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=3), False)


@pytest.mark.anyio
@pytest.mark.parametrize("service", ["order", "inventory"])
async def test_dependency_pair(service: str) -> None:
    window = Window(service, METRIC.start, METRIC.end)
    dependency, operation = dep.TARGETS[service]
    labels = dict(dependency=dependency, operation=operation, result="error")
    series = vector()
    item = series["data"]["result"][0]
    item["metric"] = labels
    metrics = await read(window, "metrics", series, dependency=True)
    assert "(dependency,operation,result)" in metrics["provenance"]

    def event(ns: int, **changes: str) -> dict[str, Any]:
        fields = {**labels, **changes}
        return dict(
            status="success",
            data=dict(
                resultType="streams",
                result=[
                    dict(
                        stream=dict(service_name="agentops-simulator-" + service),
                        values=[[str(ns), "dependency_operation", fields]],
                    )
                ],
            ),
        )

    ns = nanos(END) - 1
    for body, expected in (
        (event(ns), True),
        (event(ns, result="ok"), False),
        (event(ns, operation="ready"), False),
        (event(nanos(window.start)), False),
    ):
        logs = await read(window, "logs", body, dependency=True)
        assert dep.corroborated(window, metrics, logs) == expected
    with pytest.raises(ValueError, match="provenance"):
        dep.corroborated(window, metrics, dict(logs, summary="[]"))
    saturated = event(ns)
    saturated["data"]["result"][0]["values"] *= 40
    with pytest.raises(ValueError, match="saturated"):
        dep.project(window, "logs", saturated)
    ambiguous = event(ns)
    ambiguous["data"]["result"][0]["stream"]["result"] = "ok"
    with pytest.raises(ValueError, match="ambiguous"):
        dep.project(window, "logs", ambiguous)
    if service == "inventory":
        for fields in ({}, dict(trace_id="1" * 32, span_id="2" * 16)):
            duplicate = event(ns, **fields)
            duplicate["data"]["result"][0]["values"] *= 2
            repeated = await read(window, "logs", duplicate, dependency=True)
            with pytest.raises(ValueError):
                dep.ReservationAdapter(window, metrics, repeated)
    item["metric"] = dict(labels, operation="ready")
    ready = await read(window, "metrics", series, dependency=True)
    failure = await read(window, "logs", event(ns), dependency=True)
    assert not dep.corroborated(window, ready, failure)
    for field in ("outcome", "unknown"):
        item["metric"] = dict(dependency=dependency, operation=operation, **{field: "error"})
        with pytest.raises(ValueError):
            dep.project(window, "metrics", series)
    with pytest.raises(ValueError):
        dep.project(window, "logs", event(ns, dependency="other"))
    with pytest.raises(ValueError):
        dep.request(Window("payment", window.start, window.end), "metrics")


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("AGENTOPS_INTERVAL_SMOKE") != "1", reason="requires local telemetry"
)
async def test_local_dependency_intervals() -> None:
    end = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=15)
    for service in dep.TARGETS:
        window = Window(service, end - timedelta(seconds=60), end)
        metrics = await read(window, "metrics", None, dependency=True)
        logs = await read(window, "logs", None, dependency=True)
        for output in (metrics, logs):
            assert any(
                r["operation"] == "ready" and r["result"] == "ok"
                for r in json.loads(output["summary"])
            )
        print(
            service,
            end.isoformat(),
            metrics["records_seen"],
            logs["records_seen"],
            dep.corroborated(window, metrics, logs),
        )


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("AGENTOPS_INTERVAL_FAULT") != "local-redis-timeout",
    reason="opt-in Compose simulator mutation",
)
async def test_local_reservation() -> None:
    if os.environ.get("DOCKER_HOST") or docker("context", "show") != "desktop-linux":
        pytest.fail("requires local Docker Desktop")
    assert docker("compose", "-f", "compose.yaml", "port", "gateway", "8000") == "127.0.0.1:8080"
    state = ROOT / faults.RUNTIME_DIRECTORY / faults.STATE_FILENAME
    assert not state.exists()
    label = baseline_container("inventory")
    env = dict(os.environ)
    run_id = faults.new_run_id()
    sku = "interval-" + uuid4().hex[:12]
    with httpx.Client(timeout=10, trust_env=False) as client:

        def send(quantity: int = 1) -> int:
            return client.post(
                "http://127.0.0.1:8080/v1/checkout",
                json=dict(
                    order_id="evaluation-" + uuid4().hex[:16],
                    items=[dict(sku=sku, quantity=quantity)],
                    amount_minor=500,
                    currency="USD",
                ),
            ).status_code

        async def verify(expected: str) -> None:
            start = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=1)
            assert send() == 502
            await asyncio.sleep(25)
            assert send() == 502
            await asyncio.sleep(26)
            window = Window("inventory", start, datetime.now(UTC).replace(microsecond=0))
            metrics = await read(window, "metrics", None, dependency=True)
            logs = await read(window, "logs", None, dependency=True)
            print(
                window.end.isoformat(),
                metrics["records_seen"],
                logs["records_seen"],
                dep.corroborated(window, metrics, logs),
                flush=True,
            )
            traces = await invoke(window, dep.ReservationAdapter(window, metrics, logs))
            print(traces["summary"], flush=True)
            assert json.loads(traces["summary"]) == [expected, expected]

        assert send(100) == 200
        await verify("reservation_conflict")
        sku = "interval-" + uuid4().hex[:12]
        try:
            assert faults.inject("redis-timeout", root=ROOT, environment=env, run_id=run_id) == 0
            wait_target("inventory", env)
            await verify("redis_timeout")
        finally:
            if (
                state.exists()
                and faults.FaultState.from_json(state.read_text(encoding="utf-8")).run_id == run_id
            ):
                assert faults.clean(root=ROOT, environment=env, run_id=run_id) == 0
            wait_target("inventory", env)
            assert not state.exists() and baseline_container("inventory") == label
            assert send() == 200
            print("Inventory baseline restored", flush=True)


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("AGENTOPS_INTERVAL_FAULT")
    not in (
        "local-database",
        "local-six",
        "local-aligned-memory",
        "local-order-controls",
        "local-payment-controls",
        "local-payment-linked",
        "local-payment",
        "local-common-checkout",
        "local-order-errors",
        "local-downstream",
    ),
    reason="opt-in Compose simulator mutation",
)
async def test_local_common_checkout() -> None:
    from scripts.common_checkout import capture

    assert not os.environ.get("DOCKER_HOST") and docker("context", "show") == "desktop-linux"
    assert docker("compose", "-f", "compose.yaml", "port", "gateway", "8000") == "127.0.0.1:8080"
    state = ROOT / faults.RUNTIME_DIRECTORY / faults.STATE_FILENAME
    assert not state.exists()
    labels = {s: baseline_container(s) for s in ("order", "inventory", "payment")}
    base = ROOT / "artifacts/common-checkout" / uuid4().hex
    env = dict(os.environ)
    print(base, flush=True)
    mode = os.environ.get("AGENTOPS_INTERVAL_FAULT")
    aligned = mode == "local-aligned-memory"
    database = mode in ("local-database", "local-six")
    corroborate = (
        database
        or aligned
        or mode
        in (
            "local-order-controls",
            "local-payment-linked",
            "local-payment-controls",
        )
    )
    payment = corroborate or mode == "local-payment"
    extended = payment or mode in ("local-order-errors", "local-downstream")
    assert (
        await capture(
            base / "baseline",
            extended=extended,
            payment=payment,
            database=database,
            aligned=aligned,
            corroborate=corroborate,
        )
        == [200] * 6
    )
    scenarios: tuple[tuple[faults.ScenarioName, str, int], ...] = (
        ("redis-timeout", "inventory", 502),
        ("memory-leak", "order", 200),
    )
    if payment:
        scenarios = (("bad-configuration", "payment", 502), ("downstream-latency", "payment", 502))
    if mode == "local-payment-controls":
        scenarios = (*scenarios, ("redis-timeout", "inventory", 502))
    if mode == "local-order-controls":
        scenarios = (("memory-leak", "order", 200), ("http-500", "order", 502))
    if database:
        scenarios = (("db-pool-exhaustion", "order", 502),)
    if mode == "local-six":
        scenarios = (
            ("http-500", "order", 502),
            ("redis-timeout", "inventory", 502),
            ("bad-configuration", "payment", 502),
            ("downstream-latency", "payment", 502),
            ("memory-leak", "order", 200),
            ("db-pool-exhaustion", "order", 502),
        )
    if aligned:
        scenarios = (("memory-leak", "order", 200),)
    if mode == "local-order-errors":
        scenarios = (("http-500", "order", 502),)
    for scenario, service, status in scenarios:
        assert not state.exists() and baseline_container(service) == labels[service]
        run_id = faults.new_run_id()
        try:
            assert faults.inject(scenario, root=ROOT, environment=env, run_id=run_id) == 0
            wait_target(service, env)
            statuses = await capture(
                base / (scenario if payment else service),
                extended=extended,
                payment=payment,
                database=database,
                aligned=aligned,
                corroborate=corroborate,
            )
            print(service, statuses, flush=True)
            assert statuses == [status] * 6
        finally:
            if (
                state.exists()
                and faults.FaultState.from_json(state.read_text(encoding="utf-8")).run_id == run_id
            ):
                assert faults.clean(root=ROOT, environment=env, run_id=run_id) == 0
            wait_target(service, env)
            assert not state.exists() and baseline_container(service) == labels[service]
            with httpx.Client(timeout=10, trust_env=False) as client:
                assert (
                    client.post(
                        "http://127.0.0.1:8080/v1/checkout",
                        json=dict(
                            order_id="evaluation-" + uuid4().hex[:16],
                            items=[dict(sku="interval-" + uuid4().hex[:12], quantity=1)],
                            amount_minor=500,
                            currency="USD",
                        ),
                    ).status_code
                    == 200
                )
            print(service, "restored", flush=True)


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("AGENTOPS_INTERVAL_FAULT")
    not in ("local-inventory-controls", "local-downstream"),
    reason="opt-in simulator orders",
)
async def test_local_inventory_controls() -> None:
    from scripts.common_checkout import capture

    assert not os.environ.get("DOCKER_HOST") and docker("context", "show") == "desktop-linux"
    assert docker("compose", "-f", "compose.yaml", "port", "gateway", "8000") == "127.0.0.1:8080"
    state = ROOT / faults.RUNTIME_DIRECTORY / faults.STATE_FILENAME
    assert not state.exists()
    labels = {s: baseline_container(s) for s in ("order", "inventory")}
    base = ROOT / "artifacts/checkout-controls" / uuid4().hex
    print(base, flush=True)
    extended = os.environ.get("AGENTOPS_INTERVAL_FAULT") == "local-downstream"
    depleted, fresh = ("interval-" + uuid4().hex[:12] for _ in range(2))
    with httpx.Client(timeout=10, trust_env=False) as client:

        def send(sku: str, quantity: int) -> int:
            return client.post(
                "http://127.0.0.1:8080/v1/checkout",
                json=dict(
                    order_id="evaluation-" + uuid4().hex[:16],
                    items=[dict(sku=sku, quantity=quantity)],
                    amount_minor=500,
                    currency="USD",
                ),
            ).status_code

        assert send(depleted, 100) == 200
        await asyncio.sleep(2)
        assert (
            await capture(base / "conflict", extended=extended, skus=(depleted,) * 6) == [502] * 6
        )
        assert not state.exists()
        assert (
            await capture(base / "mixed", extended=extended, skus=(fresh, depleted) * 3)
            == [200, 502] * 3
        )
        assert not state.exists() and all(
            baseline_container(s) == label for s, label in labels.items()
        )
        assert send(fresh, 1) == 200


def test_order_log_identity() -> None:
    body = streams(nanos(END) - 1)
    stream = body["data"]["result"][0]["stream"]
    for value in (None, "0" * 32, "e" * 31, "g" * 32):
        stream.update(trace_id=value, span_id="a" * 16)
        with pytest.raises(ValueError, match="identity"):
            project(LOG, "logs", body, linked=True)
    stream["trace_id"] = "b" * 32
    rows, _ = project(LOG, "logs", body, linked=True)
    assert rows[0]["span_id"] == "a" * 16 and rows[0]["trace_id"] == "b" * 32
    body["data"]["result"][0]["values"][0][2]["trace_id"] = "b" * 32
    with pytest.raises(ValueError, match="identity"):
        project(LOG, "logs", body, linked=True)
