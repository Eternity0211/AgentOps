"""Offline signal-pair.v1 checks for synthetic, synchronized service observations."""

import json
from dataclasses import dataclass
from typing import Any

import httpx
from evaluation.live_gateway import SERVICES

from scripts.develop_discovery import scripted

Row = dict[str, Any]


@dataclass(frozen=True)
class Signal:
    metric: str
    above: float
    event: str
    status: int


SIGNALS = {
    "http-500": Signal("error_rate", 0.05, "unhandled_request_failure", 500),
    "db-pool-exhaustion": Signal("db_pool_waiters", 0, "db_pool_acquire_timeout", 503),
    "redis-timeout": Signal("dependency_timeouts", 0, "redis_operation_timeout", 504),
    "downstream-latency": Signal("p95_ms", 900, "downstream_deadline_exceeded", 504),
    "bad-configuration": Signal("configuration_rejections", 0, "configuration_value_rejected", 503),
}


def requirement(context: Row, claim: Row, start: int, end: int) -> str | None:
    """Examine only the two supporting observations. Never infer alignment from capture time."""
    signal = SIGNALS[claim["candidate_id"]]
    ids = claim["supporting_evidence_ids"]
    if (
        len(ids) != 2
        or len(set(ids)) != 2
        or not set(ids) <= set(context["evidence_ids"])
        or set(ids) & set(claim["counter_evidence_ids"])
    ):
        return "distinct admitted supporting references"
    records: dict[str, Row] = {}
    seen = set()
    for item in context["observations"]:
        if item["id"] not in ids:
            continue
        source = item["source"]
        if source not in ("metrics", "logs") or source in records or item["id"] in seen:
            return "independent metric and log"
        seen.add(item["id"])
        try:
            values = json.loads(item["summary"])
        except (TypeError, ValueError):
            return "valid observation"
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            return "single observation per source"
        records[source] = values[0]
    if len(records) != 2:
        return "both observations available"
    metric, log = records["metrics"], records["logs"]
    service = metric.get("service")
    if (
        not isinstance(service, str)
        or service not in SERVICES
        or service == "gateway"
        or service != log.get("service")
    ):
        return "same downstream service"
    for name, record in records.items():
        second = record.get("unix_second")
        if type(second) is not int:
            return f"{name}.unix_second"
        if not start <= second <= end:
            return f"{name}.unix_second within alert window"
    if metric["unix_second"] != log["unix_second"]:
        return "same sample second"
    count = log.get("occurrences")
    if type(count) is not int or count <= 0:
        return "logs.occurrences"
    if (
        log.get("event") != signal.event
        or type(log.get("status")) is not int
        or log["status"] != signal.status
    ):
        return "matching log event and status"
    value = metric.get(signal.metric)
    if signal.metric == "error_rate":
        valid = (
            isinstance(value, (float, int))
            and not isinstance(value, bool)
            and signal.above < value <= 1
        )
    else:
        valid = type(value) is int and value > signal.above
    return None if valid else f"metrics.{signal.metric}"


def checked_report(context: Row, report: Row, start: int, end: int) -> Row:
    if report["incident_id"] != context["incident_id"]:
        raise ValueError("foreign diagnosis")
    # This script only emits one unopposed hypothesis. Reject incompatible input
    # instead of dropping counter-evidence or unrelated candidates on handoff.
    if len(report["candidates"]) > 1 or any(
        c["counter_evidence_ids"] for c in report["candidates"]
    ):
        raise ValueError("unsupported scripted report")
    gaps = []
    for claim in report["candidates"]:
        if claim["candidate_id"] in SIGNALS:
            reason = requirement(context, claim, start, end)
            if reason:
                gaps.append(f"signal-pair.v1 requires {reason} in [{start},{end}]")
    if not gaps:
        return report
    # A fixed snapshot cannot supply a missing field by repeating the same query.
    return dict(
        report,
        disposition="HUMAN_HANDOFF",
        candidates=[],
        missing_evidence=[
            *report["missing_evidence"],
            *(g for c in report["candidates"] for g in c["missing_evidence"]),
            *gaps,
        ],
        explanation="Supporting observations do not establish a synchronized incident.",
    )


def paired_transport(start: int, end: int) -> httpx.MockTransport:
    survey = scripted("survey")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        response = survey.handle_request(request)
        if "plan" in body["output_schema"]["properties"]:
            return response
        data = response.json()
        message = data["choices"][0]["message"]
        message["content"] = json.dumps(
            checked_report(body["context"], json.loads(message["content"]), start, end)
        )
        return httpx.Response(200, json=data)

    return httpx.MockTransport(handler)
