"""Offline development only. Target one trace and add unmet requirements to scripted reports."""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx
from evaluation.live_gateway import SERVICES
from evaluation.recall_memory_gate import Reading, Retention
from evaluation.recall_script import respond, retained
from pydantic import ValidationError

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


@dataclass(frozen=True)
class Finding:
    gap: Gap
    requirement: str
    sample: int | None = None

    def describe(self, need: Need, start: int, end: int) -> str:
        sample = "" if self.sample is None else f" sample[{self.sample}]"
        return (
            f"retention.v1 {need.service} {self.gap.value}{sample} {self.requirement} "
            f"window=[{start},{end}] impact={need.impact_second}"
        )


def inspect_trace(need: Need, trace: tuple[str, Row] | None, start: int, end: int) -> Finding:
    """Report the first unmet requirement without copying arbitrary telemetry into the report."""
    if not start <= need.impact_second <= end:
        return Finding(Gap.WINDOW, "impact within alert window")
    if trace is None:
        return Finding(Gap.SOURCE, "admitted service trace")
    ref, record = trace
    if record.get("service") != need.service:
        return Finding(Gap.FIELD, "service")
    if "memory" not in record:
        return Finding(Gap.FIELD, "memory")
    try:
        series = Retention.model_validate_json(json.dumps(record["memory"], allow_nan=False))
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        loc = error["loc"]
        if (
            len(loc) == 3
            and loc[0] == "readings"
            and type(loc[1]) is int
            and loc[2] in Reading.model_fields
        ):
            return Finding(Gap.FIELD, str(loc[2]), loc[1])
        if len(loc) == 1 and loc[0] in Retention.model_fields:
            return Finding(Gap.FIELD, str(loc[0]))
        return Finding(Gap.FIELD, "retention schema")
    except (ValueError, TypeError, OverflowError):
        return Finding(Gap.FIELD, "retention schema")
    if series.service != need.service:
        return Finding(Gap.FIELD, "memory.service")
    previous = -1
    pending = None
    last_cycle = -1
    for i, r in enumerate(series.readings):
        if not start <= r.unix_second <= end:
            return Finding(Gap.WINDOW, "sample within alert window", i)
        if r.unix_second <= previous:
            return Finding(Gap.WINDOW, "strictly increasing unix_second", i)
        previous = r.unix_second
        if not 0 <= r.retained_bytes <= series.limit_bytes:
            return Finding(Gap.FIELD, "retained_bytes", i)
        if r.allocations < 0 or r.releases < 0:
            return Finding(Gap.FIELD, "allocations" if r.allocations < 0 else "releases", i)
        if (r.cycle is None) != (r.phase is None):
            return Finding(Gap.FIELD, "cycle" if r.cycle is None else "phase", i)
        if r.phase is not None and r.cycle is not None:
            if r.phase.value == "BEFORE":
                if pending is not None or r.cycle <= last_cycle or i == 0:
                    return Finding(Gap.WINDOW, "baseline before a new GC cycle", i)
                pending = r.cycle
            else:
                if pending != r.cycle or r.unix_second >= need.impact_second:
                    return Finding(Gap.WINDOW, "matched GC pair before impact", i)
                last_cycle, pending = r.cycle, None
    if pending is not None or last_cycle < 0:
        return Finding(Gap.WINDOW, "complete GC pair before impact")
    if previous != need.impact_second:
        return Finding(Gap.WINDOW, "final unix_second equals impact", len(series.readings) - 1)
    metric = dict(
        unix_second=need.impact_second,
        memory_retained_bytes=need.retained_bytes,
        failed_requests=need.failed_requests,
    )
    if series.readings[-1].retained_bytes != need.retained_bytes:
        return Finding(Gap.INCONCLUSIVE, "metric and trace retained_bytes agree")
    if not retained(record, metric, ref):
        return Finding(Gap.INCONCLUSIVE, "sustained retention across collection")
    return Finding(Gap.OBSERVED, "sustained retention across collection")


def assess(need: Need, trace: tuple[str, Row] | None, start: int, end: int) -> Gap:
    return inspect_trace(need, trace, start, end).gap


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


def inspect_followup(context: Row, need: Need, start: int, end: int) -> Finding:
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
    return inspect_trace(need, matches[0] if matches else None, start, end)


def followup(context: Row, need: Need, start: int, end: int) -> Gap:
    return inspect_followup(context, need, start, end).gap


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
                finding = inspect_followup(ctx, need, start, end)
                checks.append(finding.gap)
                if finding.gap != Gap.OBSERVED:
                    # The second round is terminal. Do not request the same snapshot again.
                    report["missing_evidence"].append(finding.describe(need, start, end))
                    for candidate in report["candidates"]:
                        if candidate["candidate_id"] == "memory-leak":
                            candidate["missing_evidence"].append(finding.describe(need, start, end))
                    message["content"] = json.dumps(report)
                    need = None
                    return httpx.Response(200, json=data)
            need = target(ctx, report)
            return response
        message["content"] = json.dumps(replan(ctx, need, start, end))
        return httpx.Response(200, json=data)

    return httpx.MockTransport(handler)
