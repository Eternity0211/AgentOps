"""Offline payment evidence checks. No scenario input or execution authority."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.recall_telemetry import nanos

from agentops_incident_commander.domain import EvidenceGateRules
from agentops_incident_commander.workflows.diagnosis import (
    CounterEvidenceTreatment,
    DiagnosisDisposition,
    DiagnosisReport,
    RootCauseCandidate,
)
from scripts.common_checkout_gate import result
from scripts.payment_links import ROUTE as ROUTE
from scripts.payment_links import linked as linked
from scripts.payment_observations import checkout_observations
from scripts.replay_checkout_gate import decide
from scripts.verify_common_checkout import NINE as READS
from scripts.verify_common_checkout import PUBLIC, restore, verified_rows

OUTPUT = PUBLIC.with_name("linked-payment.json")
Row = dict[str, Any]
LATE = "payment_completed_after_client_error"
FAIL = "payment_http_503"


async def review(
    store: ExperimentEvidence, *, plan: tuple[tuple[str, str, str], ...] = READS
) -> Row:
    data = verified_rows(store, plan)
    records = list(store.records.values())
    at = max(e.collected_at for e in records)
    label, rows = checkout_observations(store, data)
    matched = linked(rows, data[6], data[7], nanos(records[6].observed_to))
    summary = dict(
        observation=label,
        matched=matched,
        payment_logs=len(data[7]),
        order_error_logs=len(data[5]),
        statuses=[m["status"] for m in data[6]],
        duration_ms=sorted(e["duration_ms"] for e in data[7]),
    )
    if not matched or label not in (LATE, FAIL):
        return dict(**summary, decision=result(store, "no_corroborated_payment_failure"))
    if any(
        e.is_expired(at=at) or at - e.observed_to > EvidenceGateRules().maximum_evidence_age
        for e in records
    ):
        return dict(**summary, decision=result(store, "outdated_context"))
    candidate = RootCauseCandidate(
        candidate_id="checkout-payment-late" if label == LATE else "checkout-payment-http-503",
        rank=1,
        statement=(
            "Payment completed after client transport errors in all six failed checkouts."
            if label == LATE
            else "Payment returned HTTP 503 in all six failed checkouts."
        ),
        supporting_evidence_ids=tuple(e.id.value for e in records[6:]),
        counter_evidence_treatment=CounterEvidenceTreatment.NOT_APPLICABLE,
        uncertainty="Cause, transaction outcome and retry safety are unknown.",
        confidence_basis_points=0,
    )
    report = DiagnosisReport(
        schema_version="1.0.0",
        incident_id=store.incident.value,
        disposition=DiagnosisDisposition.CANDIDATES,
        candidates=(candidate,),
        explanation="Payment request metrics, linked access logs and checkout spans agree.",
    )
    gate = await decide(store, report.evidence_gate_claim(candidate.candidate_id), at)
    return dict(
        **summary,
        decision=result(store, "" if gate["outcome"] == "PASS" else "gate_refused", report, gate),
    )


async def replay(base: Path) -> Row:
    seen = set()
    windows = {}
    for name in ("baseline", "bad-configuration", "downstream-latency"):
        root = base / name
        store = restore(root, count=9)
        if store.incident in seen:
            raise ValueError("reused capture")
        seen.add(store.incident)
        windows[name] = dict(
            **await review(store),
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(schema_version="linked-payment/1.0.0", windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().root)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("linked payment drift")
        print("Verified linked payment replay")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
