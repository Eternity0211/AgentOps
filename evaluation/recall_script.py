"""Offline scripted model for bounded development replay. Receives model context only."""

import json
from typing import Any

import httpx

from evaluation.memory_evidence import MemorySample
from evaluation.recall_memory_gate import Retention, chronological

SOURCES = {"metrics": "METRIC", "logs": "LOG", "traces": "TRACE"}
INITIAL = (
    *tuple(
        (service, source)
        for service in ("order", "inventory", "payment")
        for source in ("metrics", "logs")
    ),
    ("gateway", "logs"),
)


def plan(context: dict[str, Any]) -> dict[str, Any]:
    reads = (("order", "traces"),) if context["prior_queries"] else INITIAL
    steps = []
    calls = []
    for i, (service, source) in enumerate(reads):
        key = f"{service}-{source}"
        steps.append(
            dict(
                step_id=key,
                objective=f"Inspect {service} {source}",
                expected_source=SOURCES[source],
                parallel_group=i // 4,
            )
        )
        calls.append(
            dict(
                step_id=key,
                tool_name="query_" + source,
                tool_version="2.0.0",
                arguments={"service": service},
            )
        )
    return {
        "plan": {
            "schema_version": "1.0.0",
            "plan_id": "bounded-reads",
            "summary": "Inspect checkout path observations",
            "steps": steps,
        },
        "tool_calls": calls,
    }


def retained(trace: dict[str, Any], metric: dict[str, Any], eid: str) -> bool:
    series = Retention.model_validate_json(json.dumps(trace["memory"]))
    samples = tuple(
        MemorySample(
            r.unix_second * 10**9,
            r.retained_bytes,
            r.allocations,
            r.releases,
            series.limit_bytes,
            (eid,),
            r.cycle,
            r.phase,
        )
        for r in series.readings
    )
    at = metric["unix_second"] * 10**9
    return (
        series.service == "order"
        and metric["failed_requests"] > 0
        and samples[-1].retained_bytes == metric["memory_retained_bytes"]
        and chronological(samples, at, at)
    )


def diagnose(context: dict[str, Any]) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema_version": "1.0.0",
        "incident_id": context["incident_id"],
        "disposition": "HUMAN_HANDOFF",
        "candidates": [],
        "missing_evidence": ["Independent causal observations"],
        "explanation": "No supported cause",
    }
    rows = {}
    for item in context["observations"]:
        if item["id"] not in context["evidence_ids"]:
            continue
        try:
            records = json.loads(item["summary"])
        except ValueError:
            continue
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
            continue
        key = (records[0].get("service"), item["source"])
        if key in rows:
            return report
        rows[key] = (records[0], item["id"])
    for service in ("order", "inventory", "payment"):
        if (service, "metrics") not in rows or (service, "logs") not in rows:
            continue
        metric, mid = rows[service, "metrics"]
        log, lid = rows[service, "logs"]
        ids = [mid, lid]
        gaps = []
        event = log.get("event")
        if event == "db_pool_acquire_timeout" and metric.get("db_pool_waiters", 0) > 0:
            cause = "db-pool-exhaustion"
        elif event == "redis_operation_timeout" and metric.get("dependency_timeouts", 0) > 0:
            cause = "redis-timeout"
        elif (
            event == "configuration_value_rejected"
            and metric.get("configuration_rejections", 0) > 0
        ):
            cause = "bad-configuration"
        elif event == "downstream_deadline_exceeded" and metric.get("p95_ms", 0) > 900:
            cause = "downstream-latency"
        elif event == "unhandled_request_failure" and metric.get("error_rate", 0) > 0.05:
            cause = "http-500"
        elif (
            service == "order"
            and event == "request_failed"
            and metric.get("memory_retained_bytes", 0) > 80_000_000
        ):
            cause = "memory-leak"
            if (service, "traces") not in rows:
                gaps.append("Chronological retention across collection")
            else:
                trace, tid = rows[service, "traces"]
                try:
                    supported = retained(trace, metric, tid)
                except (KeyError, ValueError, TypeError, OverflowError):
                    return report
                if not supported:
                    return report
                ids.append(tid)
        else:
            continue
        report.update(
            disposition="CANDIDATES",
            missing_evidence=[],
            explanation="Check current signals against the evidence gate",
            candidates=[
                dict(
                    candidate_id=cause,
                    rank=1,
                    statement=f"Suspected {cause} at {service}",
                    supporting_evidence_ids=ids,
                    counter_evidence_ids=[],
                    counter_evidence_treatment="NOT_APPLICABLE",
                    counter_evidence_explanation=None,
                    missing_evidence=gaps,
                    uncertainty="Synthetic signals only",
                    confidence_basis_points=5000,
                )
            ],
        )
        return report
    return report


def respond(request: httpx.Request) -> httpx.Response:
    body = json.loads(json.loads(request.content)["messages"][1]["content"])
    context = body["context"]
    result = plan(context) if "plan" in body["output_schema"]["properties"] else diagnose(context)
    return httpx.Response(
        200,
        json={
            # Required mock wire fields only. Never use these values in cost analysis.
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
        },
    )
