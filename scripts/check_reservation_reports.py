"""Offline report completeness checks for the pinned reservation experiment."""

import argparse
import asyncio
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence

from agentops_incident_commander.domain import EvidenceGateRules
from agentops_incident_commander.workflows.diagnosis import (
    DiagnosisReport,
    diagnosis_report_fingerprint,
)
from scripts.replay_checkout_gate import decide
from scripts.replay_reservation_gate import PUBLIC, WINDOWS, interval, restore, timeout_claim

Row = dict[str, Any]
OUTPUT = PUBLIC.with_name("reservation-reports.json")
STATEMENT = "Redis timeouts explain all observed inventory reservation failures."


async def review(store: ExperimentEvidence, report: DiagnosisReport, at: datetime) -> Row:
    """Only the unchanged proposal may reach the existing Gate."""
    reasons = []
    if report.incident_id != store.incident.value:
        reasons.append("foreign_incident")
    if len(report.candidates) != 1 or report.candidates[0].statement != STATEMENT:
        reasons.append("unsupported_scope")
    if report.missing_evidence:
        reasons.append("report_gap")
    if reasons:
        return dict(refusals=reasons, gate=None)
    candidate = report.candidates[0]
    claim = report.evidence_gate_claim(candidate.candidate_id)
    if claim.missing_evidence:
        reasons.append("candidate_gap")
    if set((*claim.supporting_evidence_ids, *claim.counter_evidence_ids)) - store.records.keys():
        reasons.append("unknown_reference")
    if len(store.records) != 3:
        reasons.append("incomplete_archive")
    else:
        required = timeout_claim(store, at)
        if required.counter_evidence_ids:
            reasons.append("conflicting_reservation")
        if set(claim.supporting_evidence_ids) != set(required.supporting_evidence_ids):
            reasons.append("support_mismatch")
        if set(claim.counter_evidence_ids) != set(required.counter_evidence_ids):
            reasons.append("counter_mismatch")
    if claim.counter_evidence_ids and claim.counter_evidence_resolved:
        reasons.append("unverified_resolution")
    return dict(refusals=reasons, gate=None if reasons else await decide(store, claim, at))


def proposals(store: ExperimentEvidence) -> dict[str, DiagnosisReport]:
    refs = [e.value for e in store.records]

    def build(
        support: list[str], treatment: str = "NOT_APPLICABLE", *, gap: bool = False
    ) -> DiagnosisReport:
        counter = treatment != "NOT_APPLICABLE"
        candidate = dict(
            candidate_id="inventory-redis-reservation-timeout",
            rank=1,
            statement=STATEMENT,
            supporting_evidence_ids=support,
            counter_evidence_ids=refs[2:] if counter else [],
            counter_evidence_treatment=treatment,
            counter_evidence_explanation="Trace requires review" if counter else None,
            uncertainty="Limited to observed failures",
            confidence_basis_points=10000,
        )
        return DiagnosisReport.model_validate_json(
            json.dumps(
                dict(
                    schema_version="1.0.0",
                    incident_id=store.incident.value,
                    disposition="CANDIDATES",
                    candidates=[candidate],
                    missing_evidence=["Need independent verification"] if gap else [],
                    explanation="Scripted reservation hypothesis",
                )
            )
        )

    return dict(
        all_support=build(refs),
        omit_trace=build(refs[:2]),
        omit_logs=build(refs[::2]),
        omit_metrics=build(refs[1:]),
        resolved=build(refs[:2], "RESOLVED"),
        unresolved=build(refs[:2], "UNRESOLVED"),
        report_gap=build(refs, gap=True),
    )


async def replay(base: Path) -> Row:
    raw = PUBLIC.read_bytes()
    pins = json.loads(raw)["windows"]
    windows = {}
    for name in WINDOWS:
        window = interval(name)
        store, at, _ = restore(base / name, window, pins[name]["sha256"])
        reports = proposals(store)
        cases = {}
        for key, report in reports.items():
            checked = await review(store, report, at)
            baseline = await decide(
                store, report.evidence_gate_claim(report.candidates[0].candidate_id), at
            )
            if checked["gate"] is not None and checked["gate"] != baseline:
                raise ValueError("gate decision changed")
            cases[key] = dict(
                report_sha256=diagnosis_report_fingerprint(report).value,
                baseline=baseline["outcome"],
                decision_sha256=baseline["decision_sha256"],
                refusals=checked["refusals"],
                checked="WITHHELD" if checked["gate"] is None else checked["gate"]["outcome"],
            )
        stale = window.end + EvidenceGateRules().maximum_evidence_age + timedelta(microseconds=1)
        aged = await review(store, reports["all_support"], stale)
        windows[name] = dict(cases=cases, stale=aged)
    return dict(
        schema_version="reservation-report-check/1.0.0",
        archive_sha256=hashlib.sha256(raw).hexdigest(),
        windows=windows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    result = asyncio.run(replay(parser.parse_args().archive))
    encoded = (json.dumps(result, sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("report replay drift")
        print("Verified reservation reports")
    else:
        with OUTPUT.open("xb") as stream:
            stream.write(encoded)
