"""Evaluator-only compatibility audit. Never convert an observation into a scored cause."""

import argparse
import asyncio
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.real_scoring import CAUSES, MODES, RULES_MODE
from evaluation.run_confirmation_v2 import MODES as CLOSED_MODES

from scripts import checkout_reports as reports
from scripts import replay_checkout_context as wire
from scripts.checkout_context import build
from scripts.checkout_snapshot import SLOTS, CheckoutSnapshot
from scripts.verify_common_checkout import restore

OUTPUT = wire.OUTPUT.with_name("checkout-compatibility.json")
ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "evaluation/recall_confirmation/protocol-v2.json"
TRUTH = ROOT / "evaluation/ground_truth/v1"
ARMS = (RULES_MODE, *MODES)
Row = dict[str, Any]
GAPS = {
    "http-500": "deployment_onset_and_version",
    "bad-configuration": "configuration_rejection_and_readiness",
    "db-pool-exhaustion": "sustained_occupancy_and_acquire_phase",
    "memory-leak": "deployment_version_and_retention_limit_behavior",
    "redis-timeout": "timeout_mechanism",
    "downstream-latency": "authorization_outlasts_client",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def mechanism(name: str, rows: list[Row]) -> bool:
    """Additional checks on a previously verified, Gate-supported window."""
    traces = rows[-1]["rows"]
    if len(traces) != 6 or len({t["trace_id"] for t in traces}) != 6:
        return False
    if name == "redis-timeout":
        return all(
            t.get("redis_status") is True
            and t.get("redis_error") == "timeout"
            and t["http"] == dict(order=502, gateway=502, inventory=503)
            for t in traces
        )
    if name == "downstream-latency":
        return all(
            t.get("transport") is True
            and t["http"] == dict(order=502, gateway=502, inventory=200, payment=200)
            and t.get("redis_status") is False
            and t.get("redis_error") is None
            and t["payment_start"] < t["client_end"] < t["payment_end"]
            for t in traces
        )
    return False


def audit_window(name: str, rows: list[Row], decision: Row, prior: Row) -> Row:
    matched = [k for k, v in prior["outcomes"].items() if v == "supported"]
    if name == "baseline":
        if matched or decision["disposition"] != "HUMAN_HANDOFF" or decision["gate"] is not None:
            raise ValueError("baseline promotion")
        return dict(status="baseline_handoff")
    (key,) = matched
    if decision != prior["controls"]["decision"] or decision["gate"]["outcome"] != "PASS":
        raise ValueError("unverified observation")
    label = TRUTH / (name + ".json")
    truth = json.loads(label.read_bytes())
    if truth["scenario_id"] != name or truth["dataset_version"] != "phase1c-v1":
        raise ValueError("wrong simulator label")
    if key in CAUSES:
        raise ValueError("observation collides with scoring taxonomy")
    verified = mechanism(name, rows)
    result = dict(
        observation=key,
        truth_sha256=digest(label),
        target=truth["target_service"],
        status="mechanism_observed" if verified else "causal_evidence_incomplete",
        check=GAPS[name],
        exact_cause_id=False,
    )
    traces = rows[-1]["rows"]
    if name == "http-500":
        result["order_status"] = [t["http"]["order"] for t in traces]
        result["deployment_reads"] = sum(r["source"] == "deployments" for r in rows)
    elif name == "bad-configuration":
        result["payment_status"] = [t["http"]["payment"] for t in traces]
        result["payment_readiness_logs"] = sum(e["route"] == "/readyz" for e in rows[7]["rows"])
    elif name == "memory-leak":
        result["retained_bytes"] = [t["memory"]["retained_bytes"] for t in traces]
        result["limits_bytes"] = sorted({t["memory"]["retention_limit_bytes"] for t in traces})
        result["deployment_reads"] = sum(r["source"] == "deployments" for r in rows)
    elif name == "db-pool-exhaustion":
        result["entry_idle"] = [t["save"]["idle"] for t in traces]
        result["entry_size"] = [t["save"]["size"] for t in traces]
        result["linked_timeout_logs"] = sum(
            e["kind"] == "timeout" and e["trace_id"] in {t["trace_id"] for t in traces}
            for e in rows[9]["rows"]
        )
    if verified and name == "downstream-latency":
        traces = rows[-1]["rows"]
        result["server_ms"] = sorted(
            (t["payment_end"] - t["payment_start"]) // 1000000 for t in traces
        )
        result["client_end_after_server_start_ms"] = sorted(
            (t["client_end"] - t["payment_start"]) // 1000000 for t in traces
        )
    return result


def verify_inputs(inputs: dict[str, CheckoutSnapshot], expected: str) -> None:
    if set(inputs) != set(ARMS):
        raise ValueError("four distinct arms required")
    for snapshot in inputs.values():
        snapshot.materialize(expected=expected)


async def audit(base: Path) -> Row:
    raw = wire.OUTPUT.read_bytes()
    if await wire.replay(base) != json.loads(raw):
        raise ValueError("mock wire drift")
    windows = json.loads(raw)["windows"]
    prior = json.loads(reports.OUTPUT.read_bytes())["windows"]
    if set(windows) != set(CAUSES) | {"baseline"} or set(GAPS) != set(CAUSES):
        raise ValueError("incomplete development cohort")
    snapshots = {}
    for name in windows:
        store = restore(base / name, count=len(SLOTS))
        snapshot = CheckoutSnapshot.capture(store)
        expected = build(store)["reads"]
        if [snapshot.read(slot, expected=snapshot.digest) for slot in SLOTS] != expected:
            raise ValueError("read round trip failed")
        verify_inputs(dict.fromkeys(ARMS, snapshot), snapshot.digest)
        snapshots[name] = snapshot
    # Load evaluator manifests only after all observations and reports are fixed.
    findings = {}
    for name, snapshot in snapshots.items():
        rows = snapshot.materialize(expected=snapshot.digest)
        findings[name] = dict(
            snapshot_sha256=snapshot.digest,
            **audit_window(name, rows, windows[name]["clean"]["decision"], prior[name]),
        )
    plan = json.loads(PROTOCOL.read_bytes())
    modes = {m for order in plan["order"] for m in order}
    if modes != set(CLOSED_MODES) or plan["history"] != "BLOCKED_EXTERNAL_DATA":
        raise ValueError("closed protocol changed")
    legacy = Counter(f"query_{source}:{service}" for service, source, _, _ in SLOTS)
    return dict(
        schema_version="checkout-compatibility/1.0.0",
        status="DEVELOPMENT_ONLY",
        wire_sha256=digest(wire.OUTPUT),
        protocol_sha256=digest(PROTOCOL),
        required_arms=list(ARMS),
        closed_protocol_arms=list(CLOSED_MODES),
        missing_arms=sorted(set(ARMS) - modes),
        history=plan["history"],
        reads=len(SLOTS),
        legacy_keys=len(legacy),
        collisions={k: v for k, v in legacy.items() if v > 1},
        independent_cases=0,
        scored_attempts=0,
        windows=findings,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(audit(parser.parse_args().base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("compatibility audit drift")
        print("Verified checkout compatibility audit")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
