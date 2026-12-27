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
from scripts.develop_http_intervals import PROM, Window

POLICY = "dependency-interval/1.0.0"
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
