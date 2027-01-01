"""Evaluate PostgreSQL save errors without claiming its internal phase."""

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

from agentops_incident_commander.domain import EvidenceGateRules
from agentops_incident_commander.workflows.diagnosis import (
    CounterEvidenceTreatment,
    DiagnosisDisposition,
    DiagnosisReport,
    RootCauseCandidate,
)
from scripts.common_checkout import DatabaseTrace
from scripts.common_checkout_gate import result
from scripts.develop_dependency_intervals import POLICY as DEP
from scripts.payment_links import linked
from scripts.payment_observations import inventory_clear
from scripts.postgres_events import POLICY as LOG
from scripts.replay_checkout_gate import decide
from scripts.verify_common_checkout import (
    NINE,
    PUBLIC,
    order_consistent,
    restore,
    verified_rows,
)

PLAN = (
    *NINE[:-1],
    ("order", "metrics", DEP),
    ("order", "logs", LOG),
    ("gateway", "traces", DatabaseTrace.policy),
)
OUTPUT = PUBLIC.with_name("database-checkout.json")
Row = dict[str, Any]


def confirmed(rows: list[Row], metrics: list[Row], events: list[Row]) -> bool:
    if len(rows) != 6 or len({t["trace_id"] for t in rows}) != 6:
        return False
    active = [m for m in metrics if m["operation"] == "save_order" and m["increase"] > 0]
    if (
        len(active) != 1
        or active[0]["result"] != "error"
        or active[0]["increase"] < 1
        or active[0]["dependency"] != "postgres"
    ):
        return False
    saves = [e for e in events if e["kind"] == "save_order"]
    if len(saves) != 6:
        return False
    for t in rows:
        save = t.get("save")
        if not save or t["http"] != dict(gateway=502, order=503, inventory=200, payment=200):
            return False
        relevant = [e for e in events if e["trace_id"] == t["trace_id"]]
        if len(relevant) != 1 or relevant[0]["kind"] != "save_order":
            return False
        event = relevant[0]
        if not (
            save["error"] is True
            and save["size"] > 0
            and save["idle"] == 0
            and event["result"] == "error"
            and event["span_id"] == t["order_span"]
            and t["order_start"]
            <= t["inventory_end"]
            <= t["payment_start"]
            <= t["payment_end"]
            <= t["client_end"]
            <= save["start"]
            <= save["end"]
            <= event["event_ns"]
            <= t["order_end"]
            and not t["transport"]
            and not t["memory"]
            and not t["redis_status"]
            and t["redis_error"] is None
        ):
            return False
    return True


async def review(store: ExperimentEvidence) -> Row:
    data = verified_rows(store, PLAN)
    records = list(store.records.values())
    trace = records[-1]
    start, end = trace.observed_from, trace.observed_to
    finish = end + timedelta(seconds=20)
    if not (
        records[0].observed_to <= start < end <= records[1].observed_from
        and records[1].observed_to - records[0].observed_from <= timedelta(seconds=30)
        and Resident.model_validate(data[0][0]).identity
        == Resident.model_validate(data[1][0]).identity
        and all(
            r.observed_from == start and r.observed_to == (finish if i % 2 == 0 else end)
            for i, r in enumerate(records[2:-1])
        )
    ):
        raise ValueError("unbound database window")
    rows = data[-1]
    at = max(r.collected_at for r in records)
    # Readiness failures occur in the same scrape interval. Never count them as orders.
    ids = {t["trace_id"] for t in rows}
    if any(e["route"] == "/readyz" and e["trace_id"] in ids for e in data[5]):
        return result(store, "contradictory_readiness_event")
    if not (
        order_consistent(
            [m for m in data[4] if m["route"] != "/readyz"],
            [e for e in data[5] if e["route"] != "/readyz"],
            rows,
            nanos(start),
            nanos(end),
            nanos(finish),
            database=True,
        )
        and inventory_clear(data[2], data[3])
        and linked(rows, data[6], data[7], nanos(finish))
        and confirmed(rows, data[8], data[9])
    ):
        return result(store, "insufficient_save_error_evidence")
    if any(
        e.is_expired(at=at) or at - e.observed_to > EvidenceGateRules().maximum_evidence_age
        for e in records
    ):
        return result(store, "outdated_context")
    candidate = RootCauseCandidate(
        candidate_id="postgres-save-error",
        rank=1,
        statement="Six PostgreSQL saves failed with no idle connections observed at entry.",
        supporting_evidence_ids=tuple(e.id.value for e in records[8:]),
        counter_evidence_treatment=CounterEvidenceTreatment.NOT_APPLICABLE,
        uncertainty="No linked timeout event. Pool exhaustion and the failure phase are unproven.",
        confidence_basis_points=0,
    )
    report = DiagnosisReport(
        schema_version="1.0.0",
        incident_id=store.incident.value,
        disposition=DiagnosisDisposition.CANDIDATES,
        candidates=(candidate,),
        explanation="Order errors follow successful inventory and payment calls.",
    )
    gate = await decide(store, report.evidence_gate_claim(candidate.candidate_id), at)
    return result(store, "" if gate["outcome"] == "PASS" else "gate_refused", report, gate)


async def replay(base: Path) -> Row:
    windows = {}
    seen: set[str] = set()
    for name in ("baseline", "db-pool-exhaustion"):
        root = base / name
        store = restore(root, count=11)
        data = verified_rows(store, PLAN)
        rows = data[-1]
        ids = {t["trace_id"] for t in rows}
        if len(ids) != 6 or seen.intersection(ids) or store.incident.value in seen:
            raise ValueError("reused database capture")
        seen.update(ids | {store.incident.value})
        windows[name] = dict(
            decision=await review(store),
            save_error_logs=sum(
                e["kind"] == "save_order" and e["result"] == "error" for e in data[9]
            ),
            readiness_error_logs=sum(e["route"] == "/readyz" for e in data[5]),
            order_error_logs=sum(e["route"] == "/v1/orders" for e in data[5]),
            order=[t["http"]["order"] for t in rows],
            sizes=[t["save"]["size"] for t in rows],
            idle=[t["save"]["idle"] for t in rows],
            failed=sum(t["save"]["error"] for t in rows),
            timeout_logs=sum(e["kind"] == "timeout" and e["trace_id"] in ids for e in data[9]),
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(schema_version="database-checkout/1.0.0", windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("database replay drift")
        print("Verified database checkout replay")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
