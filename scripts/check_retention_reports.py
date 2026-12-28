"""Offline checks for order memory retention reports on the pinned development cohort."""

import argparse
import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.resident_gate import ResidentRule, replay_resident
from evaluation.score_resident_cohort import replay as verify_archive
from pydantic import TypeAdapter

from agentops_incident_commander.domain import Evidence, EvidenceGateOutcome
from agentops_incident_commander.workflows.diagnosis import (
    DiagnosisReport,
    diagnosis_report_fingerprint,
)
from scripts.replay_checkout_gate import PRINCIPAL, decide

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "evaluation/recall_development/resident-v1.json"
OUTPUT = INPUT.with_name("retention-reports.json")
STATEMENT = (
    "Order memory retention continued after garbage collection with corresponding process growth."
)
Row = dict[str, Any]


def proposals(store: ExperimentEvidence) -> dict[str, DiagnosisReport]:
    before, after, trace = (e.value for e in store.records)
    refs = [before, after, trace]

    def build(
        support: list[str], treatment: str = "NOT_APPLICABLE", *, gap: bool = False
    ) -> DiagnosisReport:
        counter = treatment != "NOT_APPLICABLE"
        candidate = dict(
            candidate_id="order-retention",
            rank=1,
            statement=STATEMENT,
            supporting_evidence_ids=support,
            counter_evidence_ids=[after] if counter else [],
            counter_evidence_treatment=treatment,
            counter_evidence_explanation="Process growth disputed" if counter else None,
            uncertainty="Limited to observed interval",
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
                    explanation="Scripted retention hypothesis",
                )
            )
        )

    return dict(
        complete=build(refs),
        omit_before=build([after, trace]),
        omit_after=build([before, trace]),
        omit_trace=build([before, after]),
        resolved=build([before, trace], "RESOLVED"),
        unresolved=build([before, trace], "UNRESOLVED"),
        report_gap=build(refs, gap=True),
    )


async def review(store: ExperimentEvidence, report: DiagnosisReport, at: datetime) -> Row:
    """Evaluate the archived timeline independently of the proposal's selected citations."""
    reasons = []
    if report.incident_id != store.incident.value:
        reasons.append("foreign_incident")
    if len(report.candidates) != 1 or report.candidates[0].statement != STATEMENT:
        reasons.append("unsupported_scope")
    if report.missing_evidence:
        reasons.append("report_gap")
    if reasons:
        return dict(refusals=reasons, gate=None)
    claim = report.evidence_gate_claim(report.candidates[0].candidate_id)
    if claim.missing_evidence:
        reasons.append("candidate_gap")
    if claim.counter_evidence_ids:
        reasons.append(
            "unverified_resolution" if claim.counter_evidence_resolved else "unresolved_counter"
        )
    if len(store.records) != 3 or set(claim.supporting_evidence_ids) != set(store.records):
        reasons.append("incomplete_support")
    if reasons:
        return dict(refusals=reasons, gate=None)
    history = await replay_resident(store, PRINCIPAL, at, rule=ResidentRule.CONTINUOUS)
    if history.outcome != EvidenceGateOutcome.PASS:
        return dict(refusals=sorted({r.code.value for r in history.reasons}), gate=None)
    return dict(refusals=[], gate=await decide(store, claim, at))


def restore(folder: Path) -> tuple[ExperimentEvidence, datetime]:
    audit = json.loads((folder / "audit.jsonl").read_bytes().splitlines()[-1])
    at = datetime.fromisoformat(audit["at"])
    adapter = TypeAdapter(Evidence)
    records = []
    for suffix in ("", "-1", "-2"):
        (row,) = json.loads((folder / f"evidence-records{suffix}.json").read_bytes())
        records.append(adapter.validate_json(json.dumps(row["evidence"])))
    return ExperimentEvidence.restore(
        folder,
        records,
        principal=PRINCIPAL,
        incident=folder.name,
        workflow=audit["workflow"],
        batch=2,
        at=at,
    ), at


async def compare(store: ExperimentEvidence, at: datetime) -> Row:
    cases = {}
    for name, report in proposals(store).items():
        checked = await review(store, report, at)
        baseline = await decide(
            store, report.evidence_gate_claim(report.candidates[0].candidate_id), at
        )
        if checked["gate"] is not None and checked["gate"] != baseline:
            raise ValueError("changed gate decision")
        cases[name] = dict(
            report_sha256=diagnosis_report_fingerprint(report).value,
            decision_sha256=baseline["decision_sha256"],
            baseline=baseline["outcome"],
            checked="WITHHELD" if checked["gate"] is None else checked["gate"]["outcome"],
            refusals=checked["refusals"],
        )
    return cases


async def replay(root: Path) -> Row:
    raw = INPUT.read_bytes()
    if await verify_archive(root) != json.loads(raw):
        raise ValueError("development archive drift")
    pairs = []
    for i in range(1, len(json.loads(raw)["pairs"]) + 1):
        directory = root / f"pair-{i}"
        summary = json.loads((directory / "summary.json").read_bytes())
        pair = {}
        for arm in ("control", "fault"):
            store, at = restore(directory / summary[arm]["incident"])
            pair[arm] = await compare(store, at)
        pairs.append(pair)
    return dict(
        schema_version="retention-report-check/1.0.0",
        archive_sha256=hashlib.sha256(raw).hexdigest(),
        pairs=pairs,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    result = asyncio.run(replay(parser.parse_args().archive))
    encoded = (json.dumps(result, indent=2, sort_keys=True) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("retention report drift")
        print("Verified retention reports")
    else:
        with OUTPUT.open("xb") as stream:
            stream.write(encoded)
