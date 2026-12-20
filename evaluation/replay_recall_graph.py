"""Read-only FC4h graph replay with no provider or evaluator labels."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from agentops_incident_commander.application import (
    evaluate_evidence_gate,
    resolve_gate_evidence_references,
)
from agentops_incident_commander.domain import EvidenceGateRules
from agentops_incident_commander.workflows import DiagnosisReport
from evaluation.autonomous_diagnosis import investigate
from evaluation.live_gateway import local_definitions
from evaluation.observation_snapshot import SnapshotReadAdapter, load_snapshot
from evaluation.recall_script import respond
from evaluation.structured_model import StructuredEvaluationModel

PINS = Path(__file__).parent / "recall_development/multifamily-v1.json"


async def replay(dataset: Path, entry: dict[str, str], root: Path, replans: int) -> dict[str, Any]:
    identity = entry["instance_id"]
    snapshot = load_snapshot(
        dataset / "inputs" / f"{identity}.json", expected_hash=entry["input_hash"]
    )
    if snapshot["instance_id"] != identity:
        raise ValueError("snapshot identity mismatch")
    root.mkdir(parents=True)

    events: list[dict[str, Any]] = []
    reports: list[DiagnosisReport] = []

    def transport(request: httpx.Request) -> httpx.Response:
        response = respond(request)
        output = response.json()["choices"][0]["message"]["content"]
        if "disposition" in json.loads(output):
            reports.append(DiagnosisReport.model_validate_json(output))
        return response

    def journal(event: dict[str, Any]) -> None:
        events.append(dict(event))
        with (root / "journal.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")

    model = StructuredEvaluationModel("offline", journal, transport=httpx.MockTransport(transport))
    end = datetime.fromisoformat(snapshot["window_end"])
    state, services = await investigate(
        model,
        identity,
        snapshot["alert"],
        root / "evidence",
        datetime.fromisoformat(snapshot["window_start"]),
        end,
        journal,
        adapters={
            d.identity: SnapshotReadAdapter(d.name, snapshot["reads"]) for d in local_definitions()
        },
        max_replans=replans,
        evaluation_at=end + timedelta(seconds=1),
        allow_incomplete_reads=True,
    )
    reads = [e["call_id"] for e in events if e.get("event_type") == "tool.call_started"]
    calls = sum(e.get("status") == "STARTED" for e in events)
    if not (
        len(set(reads)) == len(reads) == state.budgets.used_tool_calls <= 12
        and calls == state.budgets.used_model_calls <= 4
        and len(reports) == state.budgets.used_replans + 1
        and reports[-1] == services.report
        and services.evidence is not None
    ):
        raise ValueError("incomplete replay or budget mismatch")
    rounds = []
    at = end + timedelta(seconds=1)
    for report in reports:
        decisions = []
        for candidate in report.candidates:
            claim = report.evidence_gate_claim(candidate.candidate_id)
            resolution = await resolve_gate_evidence_references(
                claim,
                tenant_id=services.evidence.tenant,
                principal=services.principal,
                reader=services.evidence,
                artifact_storage=services.evidence.storage,
                at=at,
            )
            decision = evaluate_evidence_gate(claim, resolution, rules=EvidenceGateRules(), at=at)
            decisions.append(decision)
            if {e.id.value for e in resolution.verified_evidence} != set(
                candidate.supporting_evidence_ids
            ):
                raise ValueError("unresolved citation")
        rounds.append(
            [
                dict(
                    candidate=g.candidate_id,
                    outcome=g.outcome.value,
                    reasons=[r.code.value for r in g.reasons],
                    references=len(g.evaluated_evidence_ids),
                )
                for g in decisions
            ]
        )
    if decisions != services.gates:
        raise ValueError("final Gate replay mismatch")
    return dict(
        instance_id=identity, phase=state.phase.value, reads=len(reads), calls=calls, rounds=rounds
    )


async def run(dataset: Path, root: Path) -> list[dict[str, Any]]:
    root.mkdir(parents=True)
    outcomes = []
    for i, entry in enumerate(json.loads(PINS.read_bytes())["index"]):
        for replans in (i % 2, 1 - i % 2):
            destination = root / str(replans) / entry["instance_id"]
            try:
                result = await replay(dataset, entry, destination, replans)
            except Exception as exc:
                result = {
                    "instance_id": entry["instance_id"],
                    "phase": "FAILED",
                    "error": type(exc).__name__,
                }
            result["max_replans"] = replans
            with (root / "outcomes.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(result) + "\n")
            outcomes.append(result)
    return outcomes
