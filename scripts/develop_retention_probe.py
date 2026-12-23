"""Offline development only. Select one retention read without changing diagnosis or Gate."""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx
from evaluation.live_gateway import SERVICES
from evaluation.recall_memory_gate import Retention
from evaluation.recall_script import respond, retained

from scripts.develop_discovery import build, sweep

Row = dict[str, Any]


class Gap(StrEnum):
    SOURCE = "missing_trace"
    FIELD = "missing_or_invalid_field"
    WINDOW = "time_mismatch"
    INCONCLUSIVE = "retention_not_established"
    OBSERVED = "retention_pattern_observed"


@dataclass(frozen=True)
class Need:
    incident: str
    service: str
    impact_second: int
    retained_bytes: int
    failed_requests: int


def assess(need: Need, trace: tuple[str, Row] | None, start: int, end: int) -> Gap:
    """Inspect the synthetic trace contract. No state here authorizes a Gate pass."""
    if not start <= need.impact_second <= end:
        return Gap.WINDOW
    if trace is None:
        return Gap.SOURCE
    try:
        ref, record = trace
        series = Retention.model_validate_json(json.dumps(record["memory"]))
        if record["service"] != need.service or series.service != need.service:
            return Gap.FIELD
        times = [r.unix_second for r in series.readings]
        if (
            times != sorted(set(times))
            or times[0] < start
            or times[-1] != need.impact_second
            or not any(r.phase and r.phase.value == "BEFORE" for r in series.readings)
            or not any(r.phase and r.phase.value == "AFTER" for r in series.readings)
        ):
            return Gap.WINDOW
        metric = dict(
            unix_second=need.impact_second,
            memory_retained_bytes=need.retained_bytes,
            failed_requests=need.failed_requests,
        )
        return Gap.OBSERVED if retained(record, metric, ref) else Gap.INCONCLUSIVE
    except (ValueError, KeyError, TypeError, OverflowError):
        return Gap.FIELD


def target(context: Row, report: Row) -> Need | None:
    if report["incident_id"] != context["incident_id"] or len(report["candidates"]) != 1:
        return None
    claim = report["candidates"][0]
    if (
        claim["candidate_id"] != "memory-leak"
        or not claim["missing_evidence"]
        or claim["counter_evidence_ids"]
        or context["unavailable_reads"]
    ):
        return None
    support = claim["supporting_evidence_ids"]
    if (
        len(support) != 2
        or len(set(support)) != 2
        or not set(support) <= set(context["evidence_ids"])
    ):
        return None
    seen: set[str] = set()
    records = {}
    for row in context["observations"]:
        if row["id"] not in support:
            continue
        if row["id"] in seen:
            return None
        seen.add(row["id"])
        values = json.loads(row["summary"])
        if (
            not isinstance(values, list)
            or len(values) != 1
            or not isinstance(values[0], dict)
            or row["source"] in records
        ):
            return None
        records[row["source"]] = values[0]
    if set(records) != {"metrics", "logs"}:
        return None
    metric, log = records["metrics"], records["logs"]
    service = metric.get("service")
    if (
        service not in SERVICES
        or service == "gateway"
        or service != log.get("service")
        or log.get("event") != "request_failed"
        or any(
            type(metric.get(f)) is not int
            for f in ("unix_second", "memory_retained_bytes", "failed_requests")
        )
        or metric["failed_requests"] <= 0
        or metric["memory_retained_bytes"] <= 80_000_000
    ):
        return None
    return Need(
        context["incident_id"],
        service,
        metric["unix_second"],
        metric["memory_retained_bytes"],
        metric["failed_requests"],
    )


def replan(context: Row, need: Need | None, start: int, end: int) -> Row:
    # Preserve all historical, scope, catalog and budget checks from the full survey.
    plan = sweep(context)
    if not context["prior_tool_queries"] or context["required_causal_scope"] is not None:
        return plan
    if (
        need is None
        or need.incident != context["incident_id"]
        or assess(need, None, start, end) != Gap.SOURCE
        or not any(c["arguments"]["service"] == need.service for c in plan["tool_calls"])
    ):
        raise ValueError("no bound retention request")
    return build(context, [("query_traces", need.service)])


def followup(context: Row, need: Need, start: int, end: int) -> Gap:
    if context["incident_id"] != need.incident:
        raise ValueError("foreign diagnosis")
    matches = []
    for row in context["observations"]:
        if row["id"] not in context["evidence_ids"] or row["source"] != "traces":
            continue
        values = json.loads(row["summary"])
        if (
            isinstance(values, list)
            and len(values) == 1
            and isinstance(values[0], dict)
            and values[0].get("service") == need.service
        ):
            matches.append((row["id"], values[0]))
    if len(matches) > 1:
        raise ValueError("ambiguous trace")
    return assess(need, matches[0] if matches else None, start, end)


def scripted(start: int, end: int, checks: list[Gap]) -> httpx.MockTransport:
    need: Need | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal need
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        ctx = body["context"]
        response = respond(request)
        data = response.json()
        message = data["choices"][0]["message"]
        if "plan" not in body["output_schema"]["properties"]:
            report = json.loads(message["content"])
            if need:
                state = followup(ctx, need, start, end)
                checks.append(state)
                if state != Gap.OBSERVED and any(
                    c["candidate_id"] == "memory-leak" and not c["missing_evidence"]
                    for c in report["candidates"]
                ):
                    raise ValueError("unverified scripted claim")
            need = target(ctx, report)
            return response
        message["content"] = json.dumps(replan(ctx, need, start, end))
        return httpx.Response(200, json=data)

    return httpx.MockTransport(handler)
