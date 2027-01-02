"""Replay and summarize the sealed five-read checkout plan."""

import argparse
import hashlib
import json
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.memory_evidence import GcPhase, MemorySample
from evaluation.recall_memory_gate import chronological
from evaluation.recall_telemetry import nanos
from evaluation.resident_adapter import PROBE, Resident
from pydantic import TypeAdapter

from agentops_incident_commander.domain import Evidence, validate_evidence_content
from scripts.common_checkout import CommonTraceAdapter, ExtendedTraceAdapter, LinkedPaymentTrace
from scripts.develop_dependency_intervals import POLICY
from scripts.payment_links import clean_memory_path
from scripts.replay_blinded_routing import isolated
from scripts.replay_checkout_gate import PRINCIPAL
from scripts.select_observations import Signals

PUBLIC = Path(__file__).resolve().parents[1] / "evaluation/recall_development/common-checkout.json"
PLAN = (
    ("order", "metrics", PROBE),
    ("order", "metrics", PROBE),
    ("inventory", "metrics", POLICY),
    ("inventory", "logs", POLICY),
    ("gateway", "traces", CommonTraceAdapter.policy),
)


SEVEN = (
    *PLAN[:4],
    ("order", "metrics", "linked-http-errors/1.0.0"),
    ("order", "logs", "linked-http-errors/1.0.0"),
    ("gateway", "traces", ExtendedTraceAdapter.policy),
)


NINE = (
    *SEVEN[:-1],
    ("payment", "metrics", "payment-http/1.0.0"),
    ("payment", "logs", "payment-http/1.0.0"),
    ("gateway", "traces", LinkedPaymentTrace.policy),
)


def order_consistent(
    metrics: list[dict[str, Any]],
    logs: list[dict[str, Any]],
    traces: list[dict[str, Any]],
    left: int,
    right: int,
    metric_end: int,
    *,
    payment: bool = False,
    database: bool = False,
) -> bool:
    if len(traces) != 6 or len({t["trace_id"] for t in traces}) != 6:
        return False
    failed = []
    for t in traces:
        if not left <= t["order_start"] <= t["order_end"] <= right:
            return False
        if t["http"] == dict(gateway=200, order=200, inventory=200, payment=200):
            continue
        if database:
            if t["http"] != dict(gateway=502, order=503, inventory=200, payment=200):
                return False
        elif payment:
            if t["http"] not in [
                dict(gateway=502, order=502, inventory=200, payment=status) for status in (503, 200)
            ]:
                return False
        elif t["http"] not in (
            dict(gateway=502, order=502, inventory=503),
            dict(gateway=502, order=502, inventory=409),
        ):
            return False
        failed.append(t)
    if not failed:
        return not logs and not metrics
    expected = "503" if database else "502"
    if metrics != [dict(route="/v1/orders", status=expected, evaluated_ns=metric_end)] or len(
        logs
    ) != len(failed):
        return False
    by_trace = {e["trace_id"]: e for e in logs}
    return all(
        (event := by_trace.get(t["trace_id"])) is not None
        and event["span_id"] == t["order_span"]
        and event["route"] == "/v1/orders"
        and event["status"] == expected
        and t["order_start"] <= event["event_ns"] <= t["order_end"]
        for t in failed
    )


def restore(root: Path, *, count: int = 5) -> ExperimentEvidence:
    if count not in (2, 5, 7, 9, 11, 15):
        raise ValueError("unknown plan length")
    audit = [json.loads(line) for line in (root / "audit.jsonl").read_bytes().splitlines()]
    adapter = TypeAdapter(Evidence)
    records = []
    for index in range(count):
        suffix = f"-{index}" if index else ""
        (row,) = json.loads((root / f"evidence-records{suffix}.json").read_bytes())
        records.append(adapter.validate_json(json.dumps(row["evidence"])))
    if [(a["event_type"], a["call_id"], bool(a["result_hash"])) for a in audit] != [
        (kind, item.lineage.tool_call_id.value, ok)
        for item in records
        for kind, ok in (("tool.call_started", False), ("tool.call_succeeded", True))
    ]:
        raise ValueError("unbound audit")
    return ExperimentEvidence.restore(
        root,
        records,
        principal=PRINCIPAL,
        incident=records[0].incident_id.value,
        workflow=records[0].lineage.workflow_run_id.value,
        batch=count - 1,
        at=max(e.collected_at for e in records),
    )


def signals(
    traces: list[dict[str, Any]], rss: int, linked: int, logs: int, metric: bool, reference: str
) -> Signals:
    errors = 0
    for span in sorted(traces, key=lambda r: r["order_end"]):
        if span["redis_status"]:
            if span["redis_error"] != "timeout" or span["http"].get("inventory") != 503:
                return Signals()
            errors += 1
        elif span["redis_error"] is not None or span["http"].get("inventory") != 200:
            return Signals()
    if errors != logs or linked != errors or metric != bool(errors):
        return Signals()
    if not any(t["memory"] for t in traces):
        return Signals(timeout_count=errors)
    if errors:
        return Signals()
    return retention_signals(traces, rss, reference)


def retention_signals(traces: list[dict[str, Any]], rss: int, reference: str) -> Signals:
    rows = []
    for span in sorted(traces, key=lambda r: r["order_end"]):
        m = span["memory"]
        if m:
            rows.append(
                MemorySample(
                    span["order_end"],
                    m["retained_bytes"],
                    m["retention_allocations"],
                    m["retention_releases"],
                    m["retention_limit_bytes"],
                    (reference,),
                    m.get("gc.cycle"),
                    GcPhase(m["gc.phase"]) if "gc.phase" in m else None,
                )
            )
    if len(traces) != 6 or len(rows) != 6 or len({r.retention_limit_bytes for r in rows}) != 1:
        return Signals()
    end = rows[-1].observed_at_unix_nano
    return Signals(
        trace_points=len(rows),
        retained_growth=max(0, rows[-1].retained_bytes - rows[0].retained_bytes),
        process_growth=max(0, rss),
        continuous=chronological(tuple(rows), end, end)
        and all(
            b.release_count == a.release_count
            and b.allocation_count == a.allocation_count + 1
            and b.retained_bytes > a.retained_bytes
            for a, b in pairwise(rows)
        ),
    )


def verified_rows(
    store: ExperimentEvidence, plan: tuple[tuple[str, str, str], ...]
) -> list[list[dict[str, Any]]]:
    records = list(store.records.values())
    data = []
    for item, (service, source, policy) in zip(records, plan, strict=True):
        at = records[-1].collected_at
        artifact = store.storage.retrieve(
            item.artifact_id, incident_id=store.incident, principal=PRINCIPAL, at=at
        )
        validate_evidence_content(item, artifact, at=at)
        payload = json.loads(artifact.content)
        spec = json.loads(payload["provenance"])
        rows = json.loads(payload["summary"])
        if (
            item.incident_id != store.incident
            or item.tenant_id != PRINCIPAL.tenant_id
            or item.lineage.workflow_run_id != store.workflow
            or item.id.value != "evidence-" + item.lineage.tool_call_id.value
            or item.collected_at > at
            or item.observed_to > item.collected_at
            or item.normalized_query.as_dict()["source"] != source
            or spec["version"] != item.tool_version
            or item.tool_name != "query_" + source
            or spec["tool"] != item.tool_name
            or spec["service"] != service
            or spec.get("summary_policy", spec.get("probe")) != policy
            or spec["call_id"] != item.lineage.tool_call_id.value
            or spec["window_start"] != item.observed_from.isoformat()
            or spec["window_end"] != item.observed_to.isoformat()
            or spec["records_seen"] != len(rows)
            or spec["dropped_records"] != 0
            or spec["complete_window"] is not False
        ):
            raise ValueError("unbound projection")
        if (
            "summary_sha256" in spec
            and spec["summary_sha256"] != hashlib.sha256(payload["summary"].encode()).hexdigest()
        ):
            raise ValueError("summary mismatch")
        data.append(rows)
    return data


def inspect_capture(store: ExperimentEvidence) -> tuple[Signals, dict[str, Any]]:
    extended = len(store.records) in (7, 9)
    data = verified_rows(store, NINE if len(store.records) == 9 else SEVEN if extended else PLAN)
    return inspect_rows(store, data)


def inspect_rows(
    store: ExperimentEvidence, data: list[list[dict[str, Any]]]
) -> tuple[Signals, dict[str, Any]]:
    """Use verified checkout rows with their matching evidence references."""
    extended = len(store.records) in (7, 9)
    first, last, metric, log, *extra, trace = store.records.values()
    if extended:
        order_metric, order_log, *payment = extra
        if payment:
            pm, pl = payment
            if (pm.observed_from, pm.observed_to, pl.observed_from, pl.observed_to) != (
                metric.observed_from,
                metric.observed_to,
                log.observed_from,
                log.observed_to,
            ):
                raise ValueError("mismatched payment windows")
            if (
                data[6] or data[7] or any("payment" in t["http"] for t in data[-1])
            ) and not clean_memory_path(data[-1], data[6], data[7], nanos(pm.observed_to)):
                return Signals(), dict(reason="competing_payment_path")
        if (
            order_metric.observed_from != metric.observed_from
            or order_metric.observed_to != metric.observed_to
            or order_log.observed_from != log.observed_from
            or order_log.observed_to != log.observed_to
        ):
            raise ValueError("mismatched order windows")
    if not (
        first.observed_to <= trace.observed_from == metric.observed_from == log.observed_from
        and trace.observed_to == log.observed_to <= last.observed_from
        and metric.observed_to == trace.observed_to + timedelta(seconds=20)
        and last.observed_to - first.observed_from <= timedelta(seconds=30)
    ):
        raise ValueError("invalid collection times")
    before, after = [Resident.model_validate(row[0]) for row in data[:2]]
    traces = data[-1]
    if (
        before.identity != after.identity
        or len(traces) != 6
        or len({t["trace_id"] for t in traces}) != 6
    ):
        raise ValueError("incomplete checkout window")
    left, right = nanos(trace.observed_from), nanos(trace.observed_to)
    if extended and not order_consistent(
        data[4], data[5], traces, left, right, nanos(metric.observed_to)
    ):
        return Signals(), dict(reason="unmatched_order_path")
    if any(
        not (
            left <= t["order_end"] <= right
            and left <= t["redis_start"] <= t["redis_end"] <= t["inventory_end"] <= right
        )
        for t in traces
    ):
        raise ValueError("span outside checkout interval")
    if any(not left <= r["event_ns"] < right for r in data[3]):
        raise ValueError("log outside checkout interval")
    logs = [e for e in data[3] if e["operation"] == "reserve_inventory" and e["result"] == "error"]
    errors = [t for t in traces if t["redis_status"]]
    linked = sum(
        any(
            t["trace_id"] == e["trace_id"]
            and t["inventory_span"] == e["span_id"]
            and t["redis_end"] <= e["event_ns"] <= t["inventory_end"]
            for e in logs
        )
        for t in errors
    )
    metric_error = any(
        r["operation"] == "reserve_inventory" and r["result"] == "error" and r["increase"] >= 1
        for r in data[2]
    )
    packet = signals(
        traces,
        after.anonymous_bytes - before.anonymous_bytes,
        linked,
        len(logs),
        metric_error,
        trace.id.value,
    )
    reservations = [r for r in data[3] if r["operation"] == "reserve_inventory"]
    if len(reservations) != 6 or any(r["dependency"] != "redis" for r in reservations):
        packet = Signals()
    if packet.continuous and any(
        t["http"] != {"gateway": 200, "order": 200, "payment": 200, "inventory": 200}
        for t in traces
    ):
        packet = Signals()
    return packet, dict(
        retained_growth=packet.retained_growth,
        continuous=packet.continuous,
        start=trace.observed_from.isoformat(),
        end=trace.observed_to.isoformat(),
        checkouts=len(traces),
        errors=len(errors),
        error_logs=len(logs),
        linked=linked,
        timeouts=sum(t["redis_error"] == "timeout" for t in errors),
        reservation_error_metric=metric_error,
        memory_points=sum(bool(t["memory"]) for t in traces),
        rss_change=after.anonymous_bytes - before.anonymous_bytes,
    )


def verify(root: Path) -> dict[str, Any]:
    packet, facts = inspect_capture(restore(root))
    return dict(
        choice=isolated(packet),
        **facts,
        hashes={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
        },
    )


def replay(base: Path) -> dict[str, Any]:
    return dict(
        schema_version="common-checkout/1.0.0",
        windows={name: verify(base / name) for name in ("baseline", "inventory", "order")},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(replay(parser.parse_args().base), sort_keys=True, indent=2) + "\n"
    ).encode()
    if PUBLIC.exists():
        if PUBLIC.read_bytes() != encoded:
            raise ValueError("capture drift")
        print("Verified common checkout captures")
    else:
        with PUBLIC.open("xb") as out:
            out.write(encoded)
