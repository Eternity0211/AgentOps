"""Separate offline cause proposals for the simulator's two timeout paths."""

import argparse
import asyncio
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any, NamedTuple

from evaluation.live_evidence import ExperimentEvidence
from evaluation.structured_model import SCHEMAS, ModelPurpose

from agentops_incident_commander.workflows.diagnosis import (
    CounterEvidenceTreatment,
    DiagnosisDisposition,
    DiagnosisReport,
    RootCauseCandidate,
)
from scripts import six_checkout
from scripts.checkout_context import build
from scripts.checkout_reports import challenges, unique
from scripts.checkout_snapshot import CheckoutSnapshot
from scripts.common_checkout_gate import result
from scripts.payment_links import linked
from scripts.payment_observations import observation
from scripts.replay_checkout_gate import decide
from scripts.verify_common_checkout import order_consistent, restore

OUTPUT = six_checkout.OUTPUT.with_name("checkout-causes.json")
Row = dict[str, Any]
REDIS = "redis-timeout"
LATE = "downstream-latency"
# Scoped to the local simulator defaults, never a production deadline.
DEADLINE_NS = 2_000_000_000


class Scope(NamedTuple):
    signal: str
    indices: tuple[int, ...]
    statement: str
    uncertainty: str


SCOPES = {
    REDIS: Scope(
        "redis-timeout",
        (2, 3, 10),
        "Inventory reservation failures involved Redis operations timing out.",
        "The initiating Redis fault and the ordering of downstream error propagation are unknown.",
    ),
    LATE: Scope(
        "payment_completed_after_client_error",
        (4, 5, 6, 7, 10),
        "Payment authorization latency exceeded two seconds and outlasted the order client.",
        "The transport exception type, transaction outcome and retry safety are unknown.",
    ),
}


def supported(reads: list[Row], key: str) -> bool:
    """Check the projected data independently of the names of archive directories."""
    try:
        if len(reads) != 11 or key not in SCOPES:
            return False
        data = [r["rows"] for r in reads]
        traces = data[-1]
        left, right = reads[-1]["start"], reads[-1]["end"]
        if (
            not order_consistent(
                data[4], data[5], traces, left, right, reads[4]["end"], payment=key == LATE
            )
            or not six_checkout.reservations(traces, data[2], data[3])
            or six_checkout.save_path(traces, data[8], data[9]) != "absent"
        ):
            return False
        if key == REDIS:
            return (
                not data[6]
                and not data[7]
                and all(
                    t["http"] == dict(gateway=502, order=502, inventory=503)
                    and t["redis_error"] == "timeout"
                    and t["redis_status"] is True
                    and t["order_start"]
                    <= t["redis_start"]
                    < t["redis_end"]
                    <= t["inventory_end"]
                    <= right
                    and t["redis_end"] - t["redis_start"] >= DEADLINE_NS
                    and not t["memory"]
                    for t in traces
                )
            )
        return (
            all(
                observation(t, left, right) == SCOPES[LATE].signal
                and t["payment_end"] - t["payment_start"] > DEADLINE_NS
                for t in traces
            )
            and linked(traces, data[6], data[7], reads[6]["end"])
            and all(e["duration_ms"] * 1_000_000 > DEADLINE_NS for e in data[7])
        )
    except (KeyError, TypeError, ValueError, IndexError):
        return False


def proposal(context: Row, key: str) -> DiagnosisReport:
    scope = SCOPES[key]
    candidate = RootCauseCandidate(
        candidate_id=key,
        rank=1,
        statement=scope.statement,
        uncertainty=scope.uncertainty,
        confidence_basis_points=0,
        counter_evidence_treatment=CounterEvidenceTreatment.NOT_APPLICABLE,
        supporting_evidence_ids=tuple(context["reads"][i]["id"] for i in scope.indices),
    )
    return DiagnosisReport(
        schema_version="1.0.0",
        incident_id=context["incident_id"],
        disposition=DiagnosisDisposition.CANDIDATES,
        candidates=(candidate,),
        explanation="Only the dependency behavior in these six checkouts is established.",
    )


def select(snapshot: CheckoutSnapshot, *, expected: str) -> DiagnosisReport:
    reads = snapshot.materialize(expected=expected)
    matches = [key for key in SCOPES if supported(reads, key)]
    if len(matches) == 1:
        return proposal(dict(incident_id=snapshot.incident, reads=reads), matches[0])
    return DiagnosisReport(
        schema_version="1.0.0",
        incident_id=snapshot.incident,
        disposition=DiagnosisDisposition.HUMAN_HANDOFF,
        missing_evidence=("No unique supported dependency timeout or latency mechanism.",),
        explanation="Review outside the two supported dependency paths is required.",
    )


async def review(store: ExperimentEvidence, raw: bytes) -> Row:
    try:
        json.loads(raw, object_pairs_hook=unique)
        report = SCHEMAS[ModelPurpose.DIAGNOSE].model_validate_json(raw)
        if not isinstance(report, DiagnosisReport) or len(report.candidates) != 1:
            return result(store, "no_single_cause")
        key = report.candidates[0].candidate_id
        if key not in SCOPES or len(store.records) != 11:
            return result(store, "unsupported_scope")
        context = build(store)
        if report != proposal(context, key):
            return result(store, "outside_cause_contract")
        if not supported(context["reads"], key):
            return result(store, "insufficient_cause_evidence")
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        return result(store, "invalid_input")
    observation_check = await six_checkout.review(store)
    if (
        observation_check["disposition"] != "CANDIDATES"
        or observation_check.get("observation") != SCOPES[key].signal
    ):
        return result(store, "observation_refused")
    gate = await decide(
        store, report.evidence_gate_claim(key), max(r.collected_at for r in store.records.values())
    )
    return result(store, "" if gate["outcome"] == "PASS" else "gate_refused", report, gate)


def controls(reads: list[Row], key: str) -> dict[str, bool]:
    checks = {}
    for i in SCOPES[key].indices:
        variant = deepcopy(reads)
        variant[i]["rows"] = []
        checks[f"empty_{i}"] = supported(variant, key)
    for i in range(6):
        variant = deepcopy(reads)
        trace = variant[-1]["rows"][i]
        if key == REDIS:
            trace["redis_error"] = None
        else:
            trace["client_end"] = trace["payment_end"]
        checks[f"contradiction_{i}"] = supported(variant, key)
    fast = deepcopy(reads)
    for t in fast[-1]["rows"]:
        if key == REDIS:
            t["redis_start"] = t["redis_end"] - DEADLINE_NS + 1
        else:
            start = t["payment_start"]
            t["client_end"] = start + 1_000_000_000
            t["payment_end"] = start + DEADLINE_NS
            event = next(e for e in fast[7]["rows"] if e["trace_id"] == t["trace_id"])
            event.update(event_ns=start + 1_900_000_000, duration_ms=1900)
    checks["short_duration"] = supported(fast, key)
    if any(checks.values()):
        raise ValueError("matched control accepted")
    return checks


async def replay(base: Path) -> Row:
    raw = six_checkout.OUTPUT.read_bytes()
    if await six_checkout.replay(base) != json.loads(raw):
        raise ValueError("archive drift")
    windows = {}
    for root in sorted(p for p in base.iterdir() if p.is_dir()):
        store = restore(root, count=11)
        context = build(store)
        snapshot = CheckoutSnapshot.capture(store)
        selected = select(snapshot, expected=snapshot.digest)
        checked_selection = await review(store, selected.model_dump_json().encode())
        key_selected = selected.candidates[0].candidate_id if selected.candidates else None
        checks: Row = {}
        for key in SCOPES:
            report = proposal(context, key)
            outcome = await review(store, report.model_dump_json().encode())
            if outcome["gate"] is None:
                checks[key] = dict(decision=outcome)
                continue
            if (
                outcome["gate"]["resolved"] != len(SCOPES[key].indices)
                or outcome["gate"]["outcome"] != "PASS"
            ):
                raise ValueError("unresolved cause")
            refusals = {}
            for label, edit in challenges(report, context["evidence_ids"][0]).items():
                checked = await review(store, edit)
                if checked["gate"] is not None or checked["disposition"] != "HUMAN_HANDOFF":
                    raise ValueError("invalid report promoted")
                refusals[label] = checked["reason"]
            traces = context["reads"][-1]["rows"]
            checks[key] = dict(
                decision=outcome,
                matched_control_pass=controls(context["reads"], key),
                report_refusals=refusals,
                redis_end_after_order=sum(t["redis_end"] > t["order_end"] for t in traces),
            )
        accepted = [key for key in SCOPES if checks[key]["decision"]["disposition"] == "CANDIDATES"]
        if accepted != ([key_selected] if key_selected else []) or (
            key_selected and checked_selection != checks[key_selected]["decision"]
        ):
            raise ValueError("selection and verified reports disagree")
        checks["selection"] = dict(
            key=key_selected, decision=checked_selection, snapshot_sha256=snapshot.digest
        )
        windows[root.name] = checks
    return dict(
        schema_version="checkout-causes/1.0.0",
        source_sha256=hashlib.sha256(raw).hexdigest(),
        windows=windows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("checkout cause drift")
        print("Verified checkout causes")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
