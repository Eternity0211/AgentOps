"""Offline structured diagnosis and Gate replay for the common checkout plan."""

import argparse
import asyncio
import hashlib
import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence

from agentops_incident_commander.domain import EvidenceGateRules
from agentops_incident_commander.workflows.diagnosis import (
    DiagnosisDisposition,
    DiagnosisReport,
    diagnosis_report_fingerprint,
)
from scripts.replay_blinded_routing import MEMORY, REDIS, isolated
from scripts.replay_checkout_gate import decide
from scripts.select_observations import Signals
from scripts.structured_hypothesis import parse
from scripts.verify_common_checkout import PUBLIC, inspect_capture, restore, verify

OUTPUT = PUBLIC.with_name("common-checkout-gate.json")
Row = dict[str, Any]


def support(store: ExperimentEvidence, mechanism: str) -> tuple[str, ...]:
    before, after, metric, log, *_, trace = (key.value for key in store.records)
    if mechanism == REDIS.mechanism:
        return metric, log, trace
    if mechanism == MEMORY.mechanism:
        return before, after, trace
    raise ValueError("unsupported hypothesis")


def proposal(store: ExperimentEvidence, choice: str) -> bytes:
    refs = support(store, choice)
    scope = REDIS if choice == REDIS.mechanism else MEMORY
    return json.dumps(
        dict(
            schema_version="structured-hypothesis/1.0.0",
            incident_id=store.incident.value,
            hypothesis=scope.model_dump(),
            supporting_evidence_ids=refs,
            counter_evidence_ids=[],
            counter_evidence_treatment="NOT_APPLICABLE",
            counter_evidence_explanation=None,
            missing_evidence=[],
            report_gaps=[],
            confidence_basis_points=0,
            uncertainty="Only the observed checkout interval is covered.",
            explanation="Review the linked checkout observations.",
        )
    ).encode()


def sufficient(packet: Signals, mechanism: str) -> bool:
    if packet.conflict_count:
        return False
    if mechanism == REDIS.mechanism:
        return (
            packet.timeout_count == 6
            and packet.trace_points == 0
            and not packet.continuous
            and packet.retained_growth == 0
        )
    return (
        mechanism == MEMORY.mechanism
        and not packet.timeout_count
        and packet.trace_points == 6
        and packet.continuous
        and packet.process_growth >= packet.retained_growth > 0
    )


def result(
    store: ExperimentEvidence,
    reason: str,
    report: DiagnosisReport | None = None,
    gate: Row | None = None,
) -> Row:
    accepted = gate is not None and gate["outcome"] == "PASS" and not reason
    digest = diagnosis_report_fingerprint(report).value if report else None
    if not accepted:
        report = DiagnosisReport(
            schema_version="1.0.0",
            incident_id=store.incident.value,
            disposition=DiagnosisDisposition.HUMAN_HANDOFF,
            missing_evidence=(reason,),
            explanation="Manual review is required.",
        )
    assert report is not None
    return dict(
        disposition=report.disposition.value,
        reason=reason,
        proposal_sha256=digest,
        report_sha256=diagnosis_report_fingerprint(report).value,
        gate=gate,
    )


async def review(store: ExperimentEvidence, raw: bytes, at: datetime) -> Row:
    proposed = parse(raw)
    report = proposed.report()
    mechanism = proposed.hypothesis.mechanism
    if report.incident_id != store.incident.value:
        return result(store, "foreign_incident", report)
    if len(store.records) not in (5, 7, 9) or any(
        e.collected_at > at for e in store.records.values()
    ):
        return result(store, "incomplete_capture", report)
    if proposed.report_gaps or proposed.missing_evidence or proposed.counter_evidence_ids:
        return result(store, "unresolved_evidence", report)
    if set(proposed.supporting_evidence_ids) != set(support(store, mechanism)):
        return result(store, "incorrect_references", report)
    packet, _ = inspect_capture(store)
    if not sufficient(packet, mechanism):
        return result(store, "insufficient_or_competing_signals", report)
    claim = report.evidence_gate_claim(report.candidates[0].candidate_id)
    gate = await decide(store, claim, at)
    reason = "" if gate["outcome"] == "PASS" else "gate_refused"
    if not reason and any(
        e.is_expired(at=at) or at - e.observed_to > EvidenceGateRules().maximum_evidence_age
        for e in store.records.values()
    ):
        reason = "outdated_context"
    return result(store, reason, report, gate)


async def evaluate(store: ExperimentEvidence) -> Row:
    packet, _ = inspect_capture(store)
    try:
        choice = isolated(packet)
    except (subprocess.SubprocessError, OSError):
        return dict(choice="handoff", decision=result(store, "selector_unavailable"))
    if choice not in (REDIS.mechanism, MEMORY.mechanism, "handoff"):
        return dict(choice="handoff", decision=result(store, "invalid_selection"))
    at = max(e.collected_at for e in store.records.values())
    if choice == "handoff":
        return dict(choice=choice, decision=result(store, "no_supported_hypothesis"))
    raw = proposal(store, choice)
    candidate = json.loads(raw)
    refs = candidate["supporting_evidence_ids"]
    omitted = dict(candidate, supporting_evidence_ids=refs[:-1])
    padded = dict(candidate, supporting_evidence_ids=[r.value for r in store.records])
    opposite = MEMORY.mechanism if choice == REDIS.mechanism else REDIS.mechanism
    stale = (
        min(e.observed_to for e in store.records.values() if e.id.value in refs)
        + EvidenceGateRules().maximum_evidence_age
        + timedelta(microseconds=1)
    )
    if stale >= min(e.expires_at for e in store.records.values() if e.id.value in refs):
        raise ValueError("cannot isolate evidence age from expiry")
    expired = max(e.expires_at for e in store.records.values())
    return dict(
        choice=choice,
        decision=await review(store, raw, at),
        omitted_trace=await review(store, json.dumps(omitted).encode(), at),
        padded=await review(store, json.dumps(padded).encode(), at),
        competing=await review(store, proposal(store, opposite), at),
        stale=await review(store, raw, stale),
        expired=await review(store, raw, expired),
    )


async def replay(base: Path) -> Row:
    raw = PUBLIC.read_bytes()
    pins = json.loads(raw)["windows"]
    windows = {}
    for name in ("baseline", "inventory", "order"):
        if verify(base / name) != pins[name]:
            raise ValueError("capture drift")
        windows[name] = await evaluate(restore(base / name))
    return dict(
        schema_version="common-checkout-gate/1.0.0",
        archive_sha256=hashlib.sha256(raw).hexdigest(),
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
            raise ValueError("Gate replay drift")
        print("Verified common checkout Gate replay")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
