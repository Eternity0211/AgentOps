"""Opt-in development projection for local HTTP errors. No recovery authority."""

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from evaluation.live_gateway import SERVICES, VERSION, LocalReadAdapter
from evaluation.recall_telemetry import nanos

from agentops_incident_commander.application import ToolAdapterContext

POLICY = "http-error-interval/1.0.0"
PROM = "http://127.0.0.1:19090/api/v1/query"
LOKI = "http://127.0.0.1:13100/loki/api/v1/query_range"


@dataclass(frozen=True)
class Window:
    service: str
    start: datetime
    end: datetime

    def request(self, source: str) -> tuple[str, dict[str, str]]:
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("timezone required")
        left, right = nanos(self.start), nanos(self.end)
        if (
            self.service not in SERVICES
            or not 0 <= left < right <= 2**63 - 1
            or right - left > 3600 * 10**9
        ):
            raise ValueError("invalid local interval")
        selector = '{service_name="agentops-simulator-' + self.service + '"}'
        if source == "logs":
            return LOKI, dict(query=selector, start=str(left), end=str(right), limit="40")
        if source != "metrics" or left % 10**6 or right % 10**6:
            raise ValueError("metric interval requires millisecond precision")
        query = (
            "sum by (route,status) (increase(simulator_http_server_requests_total"
            + selector
            + f"[{(right - left) // 10**6}ms]))"
        )
        return PROM, dict(query=query, time=f"{right // 10**9}.{right % 10**9 // 10**6:03d}")

    def provenance(self, source: str, summary: str, scanned: int) -> dict[str, Any]:
        endpoint, params = self.request(source)
        return dict(
            tool="query_" + source,
            version=VERSION.value,
            service=self.service,
            window_start=self.start.isoformat(),
            window_end=self.end.isoformat(),
            summary_policy=POLICY,
            requests=[dict(endpoint=endpoint, parameters=params)],
            scanned=scanned,
            dropped_records=0,
            summary_sha256=hashlib.sha256(summary.encode()).hexdigest(),
        )


def signal(route: Any, status: Any) -> tuple[str, str]:
    if not isinstance(route, str) or not re.fullmatch(r"/[A-Za-z0-9_./{}-]{0,99}", route):
        raise ValueError("invalid route")
    if not isinstance(status, str) or not re.fullmatch("[1-5][0-9]{2}", status):
        raise ValueError("invalid HTTP status")
    return route, status


def selected(route: str, status: str, payment: bool) -> bool:
    return route == "/v1/authorizations" if payment else status.startswith("5")


def project(
    window: Window,
    source: str,
    body: dict[str, Any],
    *,
    linked: bool = False,
    payment: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    if payment and (window.service != "payment" or not linked):
        raise ValueError("expected linked payment observations")
    _, params = window.request(source)
    data = body["data"]
    if (
        body.get("status") != "success"
        or body.get("warnings")
        or data["resultType"] != ("streams" if source == "logs" else "vector")
        or not isinstance(data["result"], list)
    ):
        raise ValueError("invalid telemetry response")
    rows = []
    scanned = 0
    seen = set()
    for result in data["result"]:
        if source == "metrics":
            scanned += 1
            labels = result["metric"]
            route, status = signal(labels["route"], labels["status"])
            stamp, raw = result["value"]
            if (
                set(labels) != {"route", "status"}
                or (route, status) in seen
                or type(stamp) not in (int, float)
                or stamp != float(params["time"])
                or not isinstance(raw, str)
                or not math.isfinite(float(raw))
                or float(raw) < 0
            ):
                raise ValueError("invalid metric series")
            seen.add((route, status))
            if selected(route, status, payment) and float(raw) >= 1:
                rows.append(dict(route=route, status=status, evaluated_ns=nanos(window.end)))
        else:
            stream = result["stream"]
            if stream["service_name"] != "agentops-simulator-" + window.service:
                raise ValueError("foreign stream")
            for entry in result["values"]:
                scanned += 1
                if (
                    len(entry) not in (2, 3)
                    or not isinstance(entry[0], str)
                    or not re.fullmatch("[0-9]{1,19}", entry[0])
                ):
                    raise ValueError("missing Loki timestamp")
                event = int(entry[0])
                if not nanos(window.start) <= event < nanos(window.end):
                    raise ValueError("out of range log")
                if entry[1] != "http_request":
                    continue
                metadata = entry[2] if len(entry) == 3 else {}
                fields = {}
                for name in ("http_route", "http_response_status_code"):
                    values = [r[name] for r in (stream, metadata) if name in r]
                    if len(values) != 1:
                        raise ValueError("ambiguous log attribute")
                    fields[name] = values[0]
                route, status = signal(fields["http_route"], fields["http_response_status_code"])
                if selected(route, status, payment):
                    row = dict(route=route, status=status, event_ns=event)
                    if linked:
                        for name, width in (("trace_id", 32), ("span_id", 16)):
                            ids = [r[name] for r in (stream, metadata) if name in r]
                            if (
                                len(ids) != 1
                                or not isinstance(ids[0], str)
                                or len(ids[0]) != width
                                or not re.fullmatch("[0-9a-f]+", ids[0])
                                or not int(ids[0], 16)
                            ):
                                raise ValueError("invalid HTTP identity")
                            row[name] = ids[0]
                    if payment:
                        for field, expected in (
                            ("http_request_method", "POST"),
                            ("duration_ms", None),
                        ):
                            values = [r[field] for r in (stream, metadata) if field in r]
                            if len(values) != 1 or not isinstance(values[0], str):
                                raise ValueError("missing payment field")
                            if expected is not None:
                                if values[0] != expected:
                                    raise ValueError("wrong payment method")
                            else:
                                duration = float(values[0])
                                if not math.isfinite(duration) or duration < 0:
                                    raise ValueError("invalid payment duration")
                                row["duration_ms"] = duration
                    rows.append(row)
    if scanned >= 40:
        raise ValueError("bounded projection limit")
    return rows, scanned


class IntervalAdapter(LocalReadAdapter):
    linked = False
    payment = False

    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if self.tool not in ("query_logs", "query_metrics") or set(arguments) != {"service"}:
            raise ValueError("only HTTP interval reads allowed")
        window = Window(arguments["service"], self.start, self.end)
        source = self.tool.removeprefix("query_")
        endpoint, params = window.request(source)
        async with httpx.AsyncClient(
            timeout=10, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            body = await self._get(client, endpoint, params)
        rows, scanned = project(window, source, body, linked=self.linked, payment=self.payment)
        summary = json.dumps(rows, sort_keys=True)
        spec = window.provenance(source, summary, scanned)
        if self.payment:
            spec["summary_policy"] = "payment-http/1.0.0"
        elif self.linked:
            spec["summary_policy"] = "linked-http-errors/1.0.0"
        return dict(
            source=source,
            summary=summary,
            records_seen=len(rows),
            complete_window=False,
            provenance=json.dumps(spec, sort_keys=True),
        )


def overlaps(
    metric: Mapping[str, Any],
    logs: Mapping[str, Any],
    metric_window: Window,
    log_window: Window,
    *,
    expected: tuple[str, str] | None = None,
) -> bool:
    """Check projections from trusted Gateway responses, never material supplied by a model."""
    if metric_window.service != log_window.service:
        return False
    keys = set()
    match = False
    for source, output, window in (("metrics", metric, metric_window), ("logs", logs, log_window)):
        spec = json.loads(output["provenance"])
        rows = json.loads(output["summary"])
        if (
            output["source"] != source
            or spec != window.provenance(source, output["summary"], spec["scanned"])
            or output["complete_window"] is not False
            or type(output["records_seen"]) is not int
            or not isinstance(rows, list)
            or type(spec["scanned"]) is not int
            or not len(rows) == output["records_seen"] <= spec["scanned"] < 40
        ):
            raise ValueError("interval provenance mismatch")
        for row in rows:
            key = signal(row["route"], row["status"])
            field = "evaluated_ns" if source == "metrics" else "event_ns"
            ns = row[field]
            if (
                type(ns) is not int
                or set(row) != {"route", "status", field}
                or not key[1].startswith("5")
            ):
                raise ValueError("invalid projection")
            if source == "metrics":
                if ns != nanos(window.end) or key in keys:
                    raise ValueError("invalid metric endpoint")
                keys.add(key)
            else:
                if not nanos(window.start) <= ns < nanos(window.end):
                    raise ValueError("invalid event timestamp")
                if (
                    key in keys
                    and (expected is None or key == expected)
                    and nanos(metric_window.start) < ns <= nanos(metric_window.end)
                ):
                    match = True
    return match
