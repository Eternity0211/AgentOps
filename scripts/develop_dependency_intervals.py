"""Development-only corroboration of local simulator dependency operations."""

import hashlib
import json
import math
import re
from collections.abc import Mapping
from typing import Any

import httpx
from evaluation.live_gateway import VERSION, LocalReadAdapter
from evaluation.recall_telemetry import nanos

from agentops_incident_commander.application import ToolAdapterContext
from scripts.develop_checkout_chain import TEMPO, chain, identifier
from scripts.develop_http_intervals import PROM, Window

POLICY = "dependency-interval/1.1.0"
TARGETS = {"order": ("postgres", "save_order"), "inventory": ("redis", "reserve_inventory")}
Row = dict[str, Any]


def request(window: Window, source: str) -> tuple[str, dict[str, str]]:
    if window.service not in TARGETS:
        raise ValueError("unknown dependency owner")
    endpoint, params = window.request(source)
    if source == "logs":
        params["query"] += ' |= "dependency_operation"'
        return endpoint, params
    width = (nanos(window.end) - nanos(window.start)) // 1_000_000
    query = (
        "sum by (dependency,operation,result) (increase(simulator_dependency_operations_total"
        + '{service_name="agentops-simulator-'
        + window.service
        + '"}['
        + str(width)
        + "ms]))"
    )
    return PROM, dict(query=query, time=params["time"])


def dimensions(window: Window, labels: Row) -> tuple[str, str, str]:
    dependency, operation = TARGETS[window.service]
    if (
        labels.get("dependency") != dependency
        or labels.get("operation") not in ("ready", operation)
        or labels.get("result") not in ("ok", "error")
    ):
        raise ValueError("unrecognized dependency dimensions")
    return dependency, labels["operation"], labels["result"]


def project(window: Window, source: str, body: Row) -> list[Row]:
    _, params = request(window, source)
    data = body["data"]
    if (
        body.get("status") != "success"
        or body.get("warnings")
        or data["resultType"] != ("streams" if source == "logs" else "vector")
        or not isinstance(data["result"], list)
    ):
        raise ValueError("invalid dependency response")
    rows = []
    seen = set()
    scanned = 0
    for item in data["result"]:
        if source == "metrics":
            labels = item["metric"]
            key = dimensions(window, labels)
            stamp, value = item["value"]
            if (
                set(labels) != {"dependency", "operation", "result"}
                or key in seen
                or type(stamp) not in (int, float)
                or stamp != float(params["time"])
                or not isinstance(value, str)
                or not math.isfinite(float(value))
                or float(value) < 0
            ):
                raise ValueError("invalid dependency series")
            seen.add(key)
            rows.append(dict(**labels, increase=float(value)))
        else:
            stream = item["stream"]
            if stream["service_name"] != "agentops-simulator-" + window.service:
                raise ValueError("foreign service")
            for entry in item["values"]:
                scanned += 1
                if scanned >= 40 or len(entry) not in (2, 3) or entry[1] != "dependency_operation":
                    raise ValueError("invalid or saturated dependency query")
                if not isinstance(entry[0], str) or not re.fullmatch("[0-9]{1,19}", entry[0]):
                    raise ValueError("invalid event time")
                stamp_ns = int(entry[0])
                if not nanos(window.start) <= stamp_ns < nanos(window.end):
                    raise ValueError("event outside requested interval")
                metadata = entry[2] if len(entry) == 3 else {}
                fields = {}
                for name in ("dependency", "operation", "result"):
                    values = [r[name] for r in (stream, metadata) if name in r]
                    if len(values) != 1:
                        raise ValueError("ambiguous dependency label")
                    fields[name] = values[0]
                dimensions(window, fields)
                if fields["operation"] == "reserve_inventory" and fields["result"] == "error":
                    for name in ("trace_id", "span_id"):
                        values = [r[name] for r in (stream, metadata) if name in r]
                        if len(values) > 1:
                            raise ValueError("ambiguous log identity")
                        if values:
                            fields[name] = identity(values[0], 32 if name == "trace_id" else 16)
                rows.append(dict(**fields, event_ns=stamp_ns))
    return rows


def provenance(window: Window, source: str, summary: str) -> str:
    endpoint, params = request(window, source)
    return json.dumps(
        dict(
            tool="query_" + source,
            version=VERSION.value,
            service=window.service,
            window_start=window.start.isoformat(),
            window_end=window.end.isoformat(),
            summary_policy=POLICY,
            requests=[dict(endpoint=endpoint, parameters=params)],
            dropped_records=0,
            summary_sha256=hashlib.sha256(summary.encode()).hexdigest(),
        ),
        sort_keys=True,
    )


class DependencyAdapter(LocalReadAdapter):
    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if self.tool not in ("query_logs", "query_metrics") or set(arguments) != {"service"}:
            raise ValueError("invalid dependency read")
        window = Window(arguments["service"], self.start, self.end)
        source = self.tool.removeprefix("query_")
        endpoint, params = request(window, source)
        async with httpx.AsyncClient(
            timeout=10, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            body = await self._get(client, endpoint, params)
        rows = project(window, source, body)
        summary = json.dumps(rows, sort_keys=True)
        return dict(
            source=source,
            summary=summary,
            records_seen=len(rows),
            complete_window=False,
            provenance=provenance(window, source, summary),
        )


def corroborated(window: Window, metrics: Row, logs: Row) -> bool:
    """A business operation failed. This alone cannot determine the internal cause."""
    matched = set()
    for source, output in (("metrics", metrics), ("logs", logs)):
        if (
            output["source"] != source
            or output["complete_window"] is not False
            or output["provenance"] != provenance(window, source, output["summary"])
        ):
            raise ValueError("dependency provenance mismatch")
        rows = json.loads(output["summary"])
        if (
            not isinstance(rows, list)
            or type(output["records_seen"]) is not int
            or not len(rows) == output["records_seen"] < 40
        ):
            raise ValueError("invalid record count")
        for row in rows:
            key = dimensions(window, row)
            if source == "metrics":
                value = row["increase"]
                if type(value) is not float or not math.isfinite(value) or value < 0:
                    raise ValueError("invalid increase")
                present = value >= 1
            else:
                stamp = row["event_ns"]
                if type(stamp) is not int or not nanos(window.start) <= stamp < nanos(window.end):
                    raise ValueError("invalid timestamp")
                present = stamp > nanos(window.start)
            if present and key == (*TARGETS[window.service], "error"):
                matched.add(source)
    return len(matched) == 2


def identity(value: Any, length: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) != length
        or not re.fullmatch("[0-9a-f]+", value)
        or not int(value, 16)
    ):
        raise ValueError("invalid log identity")
    return value


def reservation(window: Window, log: Row, detail: Row) -> str:
    trace = identity(log.get("trace_id"), 32)
    parent = identity(log.get("span_id"), 16)
    if window.service != "inventory" or dimensions(window, log) != (
        "redis",
        "reserve_inventory",
        "error",
    ):
        raise ValueError("unexpected reservation")
    path = chain(detail, trace, nanos(window.start), nanos(window.end), allow_transport=True)
    servers, calls = [], []
    for batch in detail["batches"]:
        if not any(
            a["key"] == "service.name"
            and a["value"]["stringValue"] == "agentops-simulator-inventory"
            for a in batch["resource"]["attributes"]
        ):
            continue
        for scope in batch["scopeSpans"]:
            for span in scope["spans"]:
                if span["name"] == "POST /v1/reservations":
                    servers.append(span)
                if span["name"] == "redis.reserve_inventory":
                    calls.append(span)
    if len(servers) != 1 or len(calls) != 1:
        raise ValueError("missing or ambiguous reservation")
    server, call = servers[0], calls[0]
    fields = {a["key"]: a["value"] for a in call["attributes"]}
    if (
        identifier(server["spanId"], 8).hex() != parent
        or call.get("parentSpanId") != server["spanId"]
        or call["kind"] != "SPAN_KIND_CLIENT"
        or call.get("status", {}).get("code") != "STATUS_CODE_ERROR"
        or len(fields) != len(call["attributes"])
        or fields.get("db.system.name") != {"stringValue": "redis"}
        or fields.get("db.operation.name") != {"stringValue": "reserve_inventory"}
        or type(log["event_ns"]) is not int
        or not int(server["startTimeUnixNano"])
        <= int(call["startTimeUnixNano"])
        <= int(call["endTimeUnixNano"])
        <= log["event_ns"]
        <= int(server["endTimeUnixNano"])
    ):
        raise ValueError("disconnected reservation")
    if path["inventory"] == 503 and fields.get("error.type") == {"stringValue": "timeout"}:
        return "redis_timeout"
    if path["inventory"] == 409 and "error.type" not in fields:
        return "reservation_conflict"
    raise ValueError("unresolved reservation failure")


class ReservationAdapter(LocalReadAdapter):
    def __init__(
        self,
        window: Window,
        metrics: Row,
        logs: Row,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__("query_traces", window.start, window.end, transport=transport)
        if window.service != "inventory" or not corroborated(window, metrics, logs):
            raise ValueError("missing reservation evidence")
        self.window = window
        self.events = [
            r
            for r in json.loads(logs["summary"])
            if r["operation"] == "reserve_inventory" and r["result"] == "error"
        ]
        keys = {identity(r.get("trace_id"), 32) for r in self.events}
        if not 0 < len(keys) == len(self.events) <= 6 or any(
            r["event_ns"] <= nanos(window.start) for r in self.events
        ):
            raise ValueError("ambiguous reservation set")
        self.inputs = [
            hashlib.sha256(r["provenance"].encode()).hexdigest() for r in (metrics, logs)
        ]

    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if arguments != {"service": "inventory"}:
            raise ValueError("invalid reservation scope")
        rows = []
        async with httpx.AsyncClient(
            timeout=5, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            for event in self.events:
                endpoint = TEMPO + "traces/" + identity(event["trace_id"], 32)
                rows.append(reservation(self.window, event, await self._get(client, endpoint, {})))
        return self.project_results(rows)

    def project_results(self, rows: list[str]) -> Row:
        if len(set(rows)) != 1:
            raise ValueError("competing reservation failures")
        return self.observations(rows, POLICY)

    def observations(self, rows: list[str], policy: str) -> Row:
        if len(rows) != len(self.events) or not set(rows) <= {
            "redis_timeout",
            "reservation_conflict",
        }:
            raise ValueError("incomplete reservation results")
        requests = [
            dict(endpoint=TEMPO + "traces/" + identity(e["trace_id"], 32), parameters={})
            for e in self.events
        ]
        summary = json.dumps(rows)
        proof = dict(
            tool=self.tool,
            version=VERSION.value,
            service="inventory",
            summary_policy=policy,
            window_start=self.start.isoformat(),
            window_end=self.end.isoformat(),
            requests=requests,
            input_sha256=self.inputs,
            summary_sha256=hashlib.sha256(summary.encode()).hexdigest(),
        )
        return dict(
            source="traces",
            summary=summary,
            records_seen=len(rows),
            complete_window=False,
            provenance=json.dumps(proof, sort_keys=True),
        )
