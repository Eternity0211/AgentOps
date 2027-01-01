"""Common read plan for an isolated six-checkout development interval."""

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from evaluation.autonomous_diagnosis import JournalAudit
from evaluation.live_evidence import ExperimentEvidence
from evaluation.live_gateway import VERSION, LocalReadAdapter, local_definitions
from evaluation.recall_telemetry import nanos
from evaluation.resident_adapter import ResidentAdapter

from agentops_incident_commander.application import ToolCallRequest, ToolGateway
from agentops_incident_commander.domain import (
    CausationId,
    CorrelationId,
    IncidentId,
    ToolCallId,
    ToolRegistry,
    WorkflowRunId,
)
from scripts.develop_checkout_chain import CheckoutAdapter, chain, identifier
from scripts.develop_dependency_intervals import DependencyAdapter
from scripts.develop_http_intervals import IntervalAdapter
from scripts.postgres_events import PostgresLogs
from scripts.replay_checkout_gate import PRINCIPAL

Row = dict[str, Any]
MEMORY = (
    "retained_bytes",
    "retention_limit_bytes",
    "retention_allocations",
    "retention_releases",
    "gc.cycle",
    "gc.phase",
)


def attributes(span: Row) -> Row:
    values = {a["key"]: a["value"] for a in span["attributes"]}
    if len(values) != len(span["attributes"]):
        raise ValueError("duplicate attribute")
    return values


def project(detail: Row, key: str, start: int, end: int, *, payment: bool = False) -> Row:
    path = chain(detail, key, start, end, allow_transport=True, allow_late_payment=payment)
    selected = {}
    for batch in detail["batches"]:
        service = next(
            a["value"]["stringValue"]
            for a in batch["resource"]["attributes"]
            if a["key"] == "service.name"
        )
        for scope in batch["scopeSpans"]:
            for span in scope["spans"]:
                name = span["name"]
                owner = {
                    "POST /v1/orders": "order",
                    "POST /v1/reservations": "inventory",
                    "redis.reserve_inventory": "inventory",
                }.get(name)
                if owner:
                    if name in selected or service != "agentops-simulator-" + owner:
                        raise ValueError("ambiguous or foreign checkout operation")
                    selected[name] = span
    if len(selected) != 3:
        raise ValueError("incomplete checkout")
    order = selected["POST /v1/orders"]
    server = selected["POST /v1/reservations"]
    call = selected["redis.reserve_inventory"]
    left, right = int(call["startTimeUnixNano"]), int(call["endTimeUnixNano"])
    db = attributes(call)
    if (
        call["kind"] != "SPAN_KIND_CLIENT"
        or call.get("parentSpanId") != server["spanId"]
        or not int(server["startTimeUnixNano"]) <= left <= right <= int(server["endTimeUnixNano"])
        or db.get("db.system.name") != {"stringValue": "redis"}
        or db.get("db.operation.name") != {"stringValue": "reserve_inventory"}
    ):
        raise ValueError("unbound Redis operation")
    error = db.get("error.type")
    if error not in (None, {"stringValue": "timeout"}):
        raise ValueError("unknown dependency error")
    memory = {}
    for attr, value in attributes(order).items():
        if not attr.startswith("process.memory."):
            continue
        field = attr.removeprefix("process.memory.")
        if field not in MEMORY:
            raise ValueError("unexpected memory field")
        if field == "gc.phase":
            phase = value["stringValue"]
            if phase not in ("BEFORE", "AFTER"):
                raise ValueError("unknown GC phase")
            memory[field] = phase
        else:
            number = value["intValue"]
            if (
                not isinstance(number, str)
                or not number.isascii()
                or not number.isdecimal()
                or len(number) > 19
            ):
                raise ValueError("invalid memory observation")
            memory[field] = int(number)
    if memory and set(memory) not in (set(MEMORY), set(MEMORY[:4])):
        raise ValueError("partial memory observation")
    return dict(
        trace_id=key,
        inventory_span=identifier(server["spanId"], 8).hex(),
        inventory_end=int(server["endTimeUnixNano"]),
        order_end=int(order["endTimeUnixNano"]),
        redis_start=left,
        redis_end=right,
        redis_error=error["stringValue"] if error else None,
        redis_status=call.get("status", {}).get("code") == "STATUS_CODE_ERROR",
        http=path,
        memory=memory,
    )


class CommonTraceAdapter(CheckoutAdapter):
    policy = "checkout-attributes/1.0.0"

    def observation(self, detail: Row, key: str) -> Row:
        return project(detail, key, nanos(self.start), nanos(self.end))


class LinkedHTTP(IntervalAdapter):
    linked = True


class PaymentHTTP(LinkedHTTP):
    payment = True


def checkout_path(
    detail: Row,
    key: str,
    start: int,
    end: int,
    *,
    payment: bool = False,
    linked_payment: bool = False,
) -> Row:
    path = chain(detail, key, start, end, allow_transport=True, allow_late_payment=payment)
    spans = [
        s for batch in detail["batches"] for scope in batch["scopeSpans"] for s in scope["spans"]
    ]
    if "inventory" in path:
        row = project(detail, key, start, end, payment=payment)
        if payment and "payment" in path:
            client = next(s for s in spans if s["name"] == "POST payment")
            server = next(s for s in spans if s["name"] == "POST /v1/authorizations")
            if linked_payment:
                row["payment_span"] = identifier(server["spanId"], 8).hex()
            row.update(
                payment_start=int(server["startTimeUnixNano"]),
                payment_end=int(server["endTimeUnixNano"]),
                client_end=int(client["endTimeUnixNano"]),
                transport="http.response.status_code" not in attributes(client),
            )
        order = next(s for s in spans if s["name"] == "POST /v1/orders")
        return dict(
            **row,
            order_span=identifier(order["spanId"], 8).hex(),
            order_start=int(order["startTimeUnixNano"]),
        )
    if path != {"gateway": 502, "order": 500} or len(spans) != 3:
        raise ValueError("unsupported early checkout path")
    # Both client and server must explicitly report 500.
    chain(detail, key, start, end)
    order = next(s for s in spans if s["name"] == "POST /v1/orders")
    if any(k.startswith("process.memory.") for k in attributes(order)):
        raise ValueError("competing memory evidence")
    return dict(
        http=path,
        trace_id=key,
        order_span=identifier(order["spanId"], 8).hex(),
        order_start=int(order["startTimeUnixNano"]),
        order_end=int(order["endTimeUnixNano"]),
    )


class ExtendedTraceAdapter(CheckoutAdapter):
    policy = "checkout-attributes/2.1.0"

    def observation(self, detail: Row, key: str) -> Row:
        return checkout_path(detail, key, nanos(self.start), nanos(self.end))


class PaymentTraceAdapter(CheckoutAdapter):
    policy = "checkout-attributes/2.2.0"

    def observation(self, detail: Row, key: str) -> Row:
        return checkout_path(detail, key, nanos(self.start), nanos(self.end), payment=True)


class LinkedPaymentTrace(CheckoutAdapter):
    policy = "checkout-attributes/2.3.0"

    def observation(self, detail: Row, key: str) -> Row:
        return checkout_path(
            detail, key, nanos(self.start), nanos(self.end), payment=True, linked_payment=True
        )


class DatabaseTrace(LinkedPaymentTrace):
    policy = "checkout-attributes/2.4.0"

    def observation(self, detail: Row, key: str) -> Row:
        row = super().observation(detail, key)
        saves = [
            (batch, span)
            for batch in detail["batches"]
            for scope in batch["scopeSpans"]
            for span in scope["spans"]
            if span["name"] == "postgres.save_order"
        ]
        if not saves:
            return row
        ((batch, span),) = saves
        attrs = attributes(span)
        if (
            [
                a["value"]["stringValue"]
                for a in batch["resource"]["attributes"]
                if a["key"] == "service.name"
            ]
            != ["agentops-simulator-order"]
            or span["kind"] != "SPAN_KIND_CLIENT"
            or identifier(span["parentSpanId"], 8).hex() != row["order_span"]
            or attrs["db.system.name"] != {"stringValue": "postgres"}
            or attrs["db.operation.name"] != {"stringValue": "save_order"}
            or not row["client_end"]
            <= int(span["startTimeUnixNano"])
            <= int(span["endTimeUnixNano"])
            <= row["order_end"]
        ):
            raise ValueError("unbound database save")
        pool = {}
        for name in ("size", "idle"):
            value = attrs["db.client.connection.pool." + name]["intValue"]
            if not re.fullmatch("[0-9]{1,5}", value):
                raise ValueError("invalid pool measurement")
            pool[name] = int(value)
        row["save"] = dict(
            span=identifier(span["spanId"], 8).hex(),
            start=int(span["startTimeUnixNano"]),
            end=int(span["endTimeUnixNano"]),
            error=span.get("status", {}).get("code") == "STATUS_CODE_ERROR",
            **pool,
        )
        return row


async def capture(
    root: Path,
    *,
    extended: bool = False,
    payment: bool = False,
    corroborate: bool = False,
    aligned: bool = False,
    database: bool = False,
    skus: tuple[str, ...] | None = None,
) -> list[int]:
    if database and (not corroborate or aligned):
        raise ValueError("database requires base checkout plan")
    if aligned and not corroborate:
        raise ValueError("aligned sampling requires full checkout evidence")
    if corroborate and not payment:
        raise ValueError("payment timing required")
    if payment and not extended:
        raise ValueError("payment requires seven reads")
    if skus is None:
        skus = ("interval-" + uuid4().hex[:12],) * 6
    if len(skus) != 6 or any(not re.fullmatch("interval-[a-f0-9]{12}", sku) for sku in skus):
        raise ValueError("six local checkout SKUs required")
    root.mkdir(parents=True)
    run = uuid4().hex
    wf = WorkflowRunId("wf-" + run)
    incident = IncidentId("dev-" + run)
    store: ExperimentEvidence | None = None

    def journal(event: Row) -> None:
        with (root / "audit.jsonl").open("a", encoding="utf-8") as out:
            print(json.dumps(event), file=out)

    async def read(service: str, adapter: ResidentAdapter | LocalReadAdapter) -> None:
        nonlocal store
        tool = "query_metrics" if isinstance(adapter, ResidentAdapter) else adapter.tool
        definition = next(d for d in local_definitions() if d.name == tool)
        gateway = ToolGateway(
            ToolRegistry((definition,)),
            {definition.identity: adapter},
            JournalAudit(journal),
            audit_id_factory=lambda: "audit-" + uuid4().hex,
        )
        call = ToolCallId("call-" + uuid4().hex)
        result = await gateway.invoke_diagnosis(
            ToolCallRequest(
                call,
                tool,
                VERSION,
                incident,
                wf,
                PRINCIPAL,
                CorrelationId("corr-" + run),
                CausationId(wf.value),
                json.dumps(dict(service=service), separators=(",", ":")),
            )
        )
        output = result.result()
        spec = json.loads(output["provenance"])
        eid = "evidence-" + call.value
        store = ExperimentEvidence(
            root,
            incident.value,
            [dict(id=eid, source=output["source"], summary=output["summary"])],
            observed_from=datetime.fromisoformat(spec["window_start"]),
            observed_to=datetime.fromisoformat(spec["window_end"]),
            provenance_by_id={
                eid: dict(
                    **spec,
                    call_id=call.value,
                    records_seen=output["records_seen"],
                    complete_window=output["complete_window"],
                )
            },
            existing=store,
            workflow=wf.value,
        )
        if len(store.records) != store.batch + 1:
            raise ValueError("rejected evidence")

    await read("order", ResidentAdapter())
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=1)
    statuses = []
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        for i, sku in enumerate(skus):
            await asyncio.sleep(
                max(0, (start + timedelta(seconds=4 * i) - datetime.now(UTC)).total_seconds())
            )
            response = await client.post(
                "http://127.0.0.1:8080/v1/checkout",
                json=dict(
                    order_id="evaluation-" + uuid4().hex[:16],
                    items=[dict(sku=sku, quantity=1)],
                    amount_minor=500,
                    currency="USD",
                ),
            )
            statuses.append(response.status_code)
            if aligned:
                await read("order", ResidentAdapter())
    if payment:
        await asyncio.sleep(2)
    end = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=1)
    await asyncio.sleep(1.1)
    await read("order", ResidentAdapter())
    await asyncio.sleep(30)
    await read("inventory", DependencyAdapter("query_metrics", start, end + timedelta(seconds=20)))
    await read("inventory", DependencyAdapter("query_logs", start, end))
    if extended:
        await read("order", LinkedHTTP("query_metrics", start, end + timedelta(seconds=20)))
        await read("order", LinkedHTTP("query_logs", start, end))
        if corroborate:
            await read("payment", PaymentHTTP("query_metrics", start, end + timedelta(seconds=20)))
            await read("payment", PaymentHTTP("query_logs", start, end))
        adapter = (
            LinkedPaymentTrace
            if corroborate
            else PaymentTraceAdapter
            if payment
            else ExtendedTraceAdapter
        )
        if database:
            await read(
                "order", DependencyAdapter("query_metrics", start, end + timedelta(seconds=20))
            )
            await read("order", PostgresLogs("query_logs", start, end))
            adapter = DatabaseTrace
        await read("gateway", adapter("query_traces", start, end))
    else:
        await read("gateway", CommonTraceAdapter("query_traces", start, end))
    return statuses
