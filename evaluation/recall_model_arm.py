"""Label-blind model arm for the multi-family recall comparison."""

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx

from agentops_incident_commander.application import (
    evaluate_evidence_gate,
    resolve_gate_evidence_references,
)
from agentops_incident_commander.domain import EvidenceGateDecision, EvidenceGateRules
from agentops_incident_commander.workflows import DiagnosisReport
from evaluation.autonomous_diagnosis import AutonomousServices, EvidenceStrategy, investigate
from evaluation.live_gateway import local_definitions
from evaluation.observation_snapshot import SnapshotReadAdapter, load_snapshot
from evaluation.run_snapshot_comparison import ComparisonModel
from evaluation.structured_model import (
    ModelPurpose,
    StructuredResult,
    StructuredTransportProfile,
    fingerprint,
)

Arm = Literal["single-agent", "controlled-graph"]
PHYSICAL = 6
LOGICAL = 4
READS = 12
PROFILE = StructuredTransportProfile.CANDIDATE_1_12
STRATEGY = EvidenceStrategy.GC_AWARE_CAUSAL_SCOPE


class Recorder(ComparisonModel):
    def __init__(self, key: str, root: Path, transport: httpx.BaseTransport) -> None:
        self.root = root
        self.events: list[dict[str, Any]] = []
        self.reports: list[DiagnosisReport] = []
        self.logical = 0
        super().__init__(key, self.record, transport=transport, max_calls=PHYSICAL, profile=PROFILE)

    def record(self, event: dict[str, Any]) -> None:
        # The shared adapter emits duration only from its finally block.
        # Unexpected response shapes can escape with the original STARTED
        # status. Preserve the exception and close that same attempt once.
        if event.get("status") == "STARTED" and "duration_ms" in event:
            event = {**event, "status": "FAILED", "error_code": "UNCLASSIFIED_CALL_FAILURE"}
        with (self.root / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.events.append(dict(event))

    @staticmethod
    def request_payload(
        purpose: ModelPurpose,
        context: dict[str, Any],
        *,
        repair: dict[str, Any] | None = None,
        profile: StructuredTransportProfile = PROFILE,
    ) -> dict[str, Any]:
        payload = ComparisonModel.request_payload(purpose, context, repair=repair, profile=profile)
        if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > 65536:
            raise ValueError("request byte reservation exceeded")
        return payload

    def invoke(
        self,
        purpose: ModelPurpose,
        context: dict[str, Any],
        *,
        gate: EvidenceGateDecision | None = None,
    ) -> StructuredResult:
        if purpose not in (ModelPurpose.PLAN, ModelPurpose.DIAGNOSE) or self.logical >= LOGICAL:
            raise ValueError("diagnosis call refused")
        self.logical += 1
        result = super().invoke(purpose, context, gate=gate)
        if isinstance(result.output, DiagnosisReport):
            self.reports.append(result.output)
            self.record(
                {
                    "kind": "validated-diagnosis",
                    "round": len(self.reports),
                    "report_hash": fingerprint(result.output.model_dump(mode="json")),
                    "disposition": result.output.disposition.value,
                    "missing_count": len(result.output.missing_evidence),
                    "candidates": [
                        {
                            "rank": c.rank,
                            "candidate_id": c.candidate_id,
                            "supporting": list(c.supporting_evidence_ids),
                            "counter": list(c.counter_evidence_ids),
                            "missing_count": len(c.missing_evidence),
                        }
                        for c in result.output.candidates
                    ],
                }
            )
        return result

    def usage(self) -> dict[str, Any]:
        starts = [e for e in self.events if e.get("status") == "STARTED"]
        ends = [e for e in self.events if e.get("status") in ("FAILED", "SUCCEEDED")]
        complete = (
            bool(starts)
            and [e["call_number"] for e in starts] == [e["call_number"] for e in ends]
            and all(isinstance(e["usage"], dict) for e in ends)
        )
        tokens_in = sum(e["usage"]["prompt_tokens"] for e in ends) if complete else None
        tokens_out = sum(e["usage"]["completion_tokens"] for e in ends) if complete else None
        return dict(
            logical=self.logical,
            physical=len(starts),
            reads=sum(e.get("event_type") == "tool.call_started" for e in self.events),
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            estimated_nanousd=tokens_in * 300 + tokens_out * 1200
            if tokens_in is not None and tokens_out is not None
            else None,
            unknown_references=sum(e.get("error_code") == "UNKNOWN_REFERENCE" for e in ends),
        )


async def decisions(
    model: Recorder, services: AutonomousServices, at: datetime
) -> list[dict[str, Any]]:
    store = services.evidence
    if store is None or not model.reports or model.reports[-1] != services.report:
        raise ValueError("missing final report")
    rounds = []
    for report in model.reports:
        gates = []
        candidates = []
        for candidate in report.candidates:
            claim = report.evidence_gate_claim(candidate.candidate_id)
            resolution = await resolve_gate_evidence_references(
                claim,
                tenant_id=store.tenant,
                principal=services.principal,
                reader=store,
                artifact_storage=store.storage,
                at=at,
            )
            decision = evaluate_evidence_gate(claim, resolution, rules=EvidenceGateRules(), at=at)
            gates.append(decision)
            cited = set(candidate.supporting_evidence_ids) | set(candidate.counter_evidence_ids)
            resolved = {item.id.value for item in resolution.verified_evidence}
            candidates.append(
                dict(
                    candidate_id=candidate.candidate_id,
                    rank=candidate.rank,
                    outcome=decision.outcome.value,
                    reasons=[r.code.value for r in decision.reasons],
                    cited=sorted(cited),
                    unresolved=sorted(cited - resolved),
                    gate_input=decision.input_fingerprint.value,
                )
            )
        rounds.append(
            dict(
                report_hash=fingerprint(report.model_dump(mode="json")),
                disposition=report.disposition.value,
                missing_count=len(report.missing_evidence),
                candidates=candidates,
            )
        )
    if gates != services.gates:
        raise ValueError("final decision mismatch")
    return rounds


async def run_case(
    path: Path,
    expected_hash: str,
    mode: Arm,
    root: Path,
    protocol_hash: str,
    *,
    key: str,
    transport: httpx.BaseTransport,
) -> dict[str, Any]:
    if type(transport) not in (httpx.MockTransport, httpx.HTTPTransport):
        raise ValueError("unclassified transport")
    if mode not in ("single-agent", "controlled-graph"):
        raise ValueError("unsupported model arm")
    snapshot = load_snapshot(path, expected_hash=expected_hash)
    identity = snapshot["instance_id"]
    if path.stem != identity:
        raise ValueError("input identity mismatch")
    directory = root / mode / identity
    directory.mkdir(parents=True)
    model = Recorder(key, directory, transport)
    end = datetime.fromisoformat(snapshot["window_end"])
    at = end + timedelta(seconds=1)
    outcome: dict[str, Any] = dict(
        instance_id=identity,
        input_hash=expected_hash,
        protocol_hash=protocol_hash,
        mode=mode,
        status="FAILED",
        profile=PROFILE.value,
        evidence_strategy=STRATEGY.value,
        transport_kind="MOCK" if isinstance(transport, httpx.MockTransport) else "EXTERNAL",
    )
    started = time.monotonic_ns()
    try:
        state, services = await investigate(
            model,
            identity,
            snapshot["alert"],
            directory / "evidence",
            datetime.fromisoformat(snapshot["window_start"]),
            end,
            model.record,
            adapters={
                d.identity: SnapshotReadAdapter(d.name, snapshot["reads"])
                for d in local_definitions()
            },
            single_pass=mode == "single-agent",
            evaluation_at=at,
            allow_incomplete_reads=True,
            evidence_strategy=STRATEGY,
        )
        duration = time.monotonic_ns() - started
        usage = model.usage()
        if not (
            usage["reads"] == state.budgets.used_tool_calls <= READS
            and model.logical == state.budgets.used_model_calls <= LOGICAL
            and usage["physical"] <= PHYSICAL
            and len(model.reports) == 1 + state.budgets.used_replans
        ):
            raise ValueError("workflow accounting mismatch")
        rounds = await decisions(model, services, at)
        outcome.update(status="SUCCEEDED", phase=state.phase.value, rounds=rounds)
    except Exception as exc:
        duration = time.monotonic_ns() - started
        outcome["error_type"] = type(exc).__name__
    outcome.update(duration_ms=duration // 1_000_000, usage=model.usage())
    with (directory / "result.json").open("x", encoding="utf-8") as stream:
        json.dump(outcome, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    return outcome
