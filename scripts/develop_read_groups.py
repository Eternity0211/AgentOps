"""Opt-in offline planning experiment. The original graph still compiles every call."""

from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
from evaluation.recall_model_arm import Recorder
from evaluation.structured_model import (
    InvestigationProposal,
    ModelPurpose,
    StructuredResult,
    fingerprint,
)

from agentops_incident_commander.domain import EvidenceGateDecision, InvalidDomainValueError


def partition(proposal: InvestigationProposal, width: int) -> InvestigationProposal:
    """Split groups in stable step order without merging or reordering existing barriers."""
    if type(width) is not int or not 1 <= width <= 4:
        raise InvalidDomainValueError("invalid local parallelism budget")
    steps = proposal.plan.steps
    original = {s.step_id: s.parallel_group for s in steps}
    if any(original[d] > s.parallel_group for s in steps for d in s.depends_on):
        raise InvalidDomainValueError("dependency contradicts group order")
    if max(Counter(original.values()).values()) <= width and all(
        original[d] < s.parallel_group for s in steps for d in s.depends_on
    ):
        return proposal

    assigned: dict[str, int] = {}
    group = -1
    for old in sorted(set(original.values())):
        members: set[str] = set()
        group += 1
        for step in steps:
            if step.parallel_group != old:
                continue
            if len(members) == width or members.intersection(step.depends_on):
                group += 1
                members.clear()
            assigned[step.step_id] = group
            members.add(step.step_id)
    raw = proposal.model_dump(mode="python")
    for row in raw["plan"]["steps"]:
        row["parallel_group"] = assigned[row["step_id"]]
    return InvestigationProposal.model_validate(raw)


class DevelopmentRecorder(Recorder):
    """Only scripted transport is allowed for this unfrozen candidate."""

    def __init__(self, root: Path, transport: httpx.MockTransport) -> None:
        if type(transport) is not httpx.MockTransport:
            raise ValueError("development requires a mock transport")
        super().__init__("offline", root, transport)

    def invoke(
        self,
        purpose: ModelPurpose,
        context: dict[str, Any],
        *,
        gate: EvidenceGateDecision | None = None,
    ) -> StructuredResult:
        result = super().invoke(purpose, context, gate=gate)
        if purpose != ModelPurpose.PLAN or not isinstance(result.output, InvestigationProposal):
            return result
        original = result.output
        width = context["budgets"]["parallelism"]
        event = {
            "kind": "read-group-partition",
            "version": "1.0.0",
            "request_hash": result.request_hash,
            "original": fingerprint(original.model_dump(mode="json")),
            "width": width,
        }
        try:
            candidate = partition(original, width)
        except ValueError:
            self.record({**event, "decision": "REFUSED"})
            raise
        self.record(
            {
                **event,
                "decision": "UNCHANGED" if original is candidate else "SPLIT",
                "effective": fingerprint(candidate.model_dump(mode="json")),
                "groups": [s.parallel_group for s in candidate.plan.steps],
            }
        )
        return replace(result, output=candidate)
