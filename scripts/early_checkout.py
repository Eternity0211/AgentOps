"""Verify a bounded order HTTP failure observation without inferring its internal cause."""

import argparse
import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.recall_telemetry import nanos
from evaluation.resident_adapter import Resident

from agentops_incident_commander.workflows.diagnosis import (
    CounterEvidenceTreatment,
    DiagnosisDisposition,
    DiagnosisReport,
    RootCauseCandidate,
)
from scripts.common_checkout_gate import result
from scripts.replay_checkout_gate import decide
from scripts.verify_common_checkout import PLAN, PUBLIC, restore, verified_rows

OUTPUT = PUBLIC.with_name("early-checkout.json")
EXTENDED = (
    *PLAN[:4],
    ("order", "metrics", "linked-http-errors/1.0.0"),
    ("order", "logs", "linked-http-errors/1.0.0"),
    ("gateway", "traces", "checkout-attributes/2.0.0"),
)
Row = dict[str, Any]


def linked(
    metrics: list[Row], logs: list[Row], traces: list[Row], left: int, right: int, metric_end: int
) -> bool:
    if (
        metrics != [dict(route="/v1/orders", status="500", evaluated_ns=metric_end)]
        or len(logs) != 6
        or len(traces) != 6
    ):
        return False
    by_trace = {r["trace_id"]: r for r in logs}
    if len(by_trace) != 6 or len({t["trace_id"] for t in traces}) != 6:
        return False
    for trace in traces:
        event = by_trace.get(trace["trace_id"])
        if (
            not event
            or trace["http"] != {"gateway": 502, "order": 500}
            or "memory" in trace
            or "inventory_span" in trace
            or event["route"] != "/v1/orders"
            or event["status"] != "500"
            or event["span_id"] != trace["order_span"]
            or not left <= trace["order_start"] <= event["event_ns"] <= trace["order_end"] <= right
        ):
            return False
    return True


async def evaluate(
    store: ExperimentEvidence, *, plan: tuple[tuple[str, str, str], ...] = EXTENDED
) -> Row:
    before, after, dependencies, operations, metrics, logs, *payment, traces = verified_rows(
        store, plan
    )
    first, last, dependency, operation, metric, log, *extra, trace = store.records.values()
    if extra:
        pm, pl = extra
        if (pm.observed_from, pm.observed_to, pl.observed_from, pl.observed_to) != (
            metric.observed_from,
            metric.observed_to,
            log.observed_from,
            log.observed_to,
        ):
            raise ValueError("unbound payment window")
        if any(payment):
            return result(store, "competing_payment_path")
    start, end = trace.observed_from, trace.observed_to
    if not (
        first.observed_to <= start < end <= last.observed_from
        and last.observed_to - first.observed_from <= timedelta(seconds=30)
        and all(e.observed_from == start for e in (dependency, operation, metric, log))
        and dependency.observed_to == metric.observed_to == end + timedelta(seconds=20)
        and operation.observed_to == log.observed_to == end
        and len(before) == len(after) == 1
        and Resident.model_validate(before[0]).identity
        == Resident.model_validate(after[0]).identity
        and len(traces) == len({t["trace_id"] for t in traces}) == 6
    ):
        raise ValueError("unbound checkout window")
    competing = any(e["operation"] == "reserve_inventory" for e in operations) or any(
        e["operation"] == "reserve_inventory" and e["increase"] > 0 for e in dependencies
    )
    supported = not competing and linked(
        metrics, logs, traces, nanos(start), nanos(end), nanos(metric.observed_to)
    )
    if not supported:
        return result(store, "unsupported_order_failure")
    candidate = RootCauseCandidate(
        candidate_id="checkout-order-http-500",
        rank=1,
        statement="All six checkouts returned order 500 and gateway 502.",
        supporting_evidence_ids=(metric.id.value, log.id.value, trace.id.value),
        counter_evidence_treatment=CounterEvidenceTreatment.NOT_APPLICABLE,
        uncertainty="Internal cause and deployment attribution are unknown.",
        confidence_basis_points=0,
    )
    report = DiagnosisReport(
        schema_version="1.0.0",
        incident_id=store.incident.value,
        disposition=DiagnosisDisposition.CANDIDATES,
        candidates=(candidate,),
        explanation="Order request errors and checkout traces agree.",
    )
    gate = await decide(
        store,
        report.evidence_gate_claim(candidate.candidate_id),
        max(e.collected_at for e in store.records.values()),
    )
    return result(store, "" if gate["outcome"] == "PASS" else "gate_refused", report, gate)


async def replay(base: Path) -> Row:
    windows = {}
    for name in ("baseline", "order"):
        root = base / name
        store = restore(root, count=7)
        decision = await evaluate(store)
        rows = verified_rows(store, EXTENDED)
        windows[name] = dict(
            start=list(store.records.values())[-1].observed_from.isoformat(),
            decision=decision,
            order_errors=len(rows[5]),
            order_500_traces=sum(t["http"].get("order") == 500 for t in rows[6]),
            error_metric=any(m["status"] == "500" for m in rows[4]),
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(schema_version="early-checkout/1.0.0", windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().base)), indent=2, sort_keys=True) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("early checkout drift")
        print("Verified early checkout replay")
    else:
        with OUTPUT.open("xb") as stream:
            stream.write(encoded)
