"""Offline experiment with bounded same-service companion reads."""

import json
from dataclasses import replace
from typing import Any

from evaluation.live_gateway import local_definitions
from evaluation.structured_model import (
    InvestigationProposal,
    ModelPurpose,
    StructuredResult,
    compile_real_plan,
    fingerprint,
)

from agentops_incident_commander.application import PlanningBudgets
from agentops_incident_commander.domain import EvidenceGateDecision, ToolRegistry
from scripts.develop_read_groups import DevelopmentRecorder

PAIRS = {"query_metrics": ("query_logs", "LOG"), "query_logs": ("query_metrics", "METRIC")}


def augment(result: StructuredResult, context: dict[str, Any]) -> StructuredResult:
    if (
        not isinstance(result.output, InvestigationProposal)
        or context["prior_queries"]
        or context["prior_tool_queries"]
    ):
        return result
    if context["environment"] != "local" or context["read_only"] is not True:
        raise ValueError("local read-only planning required")
    limits = context["budgets"]
    steps = min(limits["steps"], limits["calls"], 8)
    width = min(4, limits["parallelism"])
    budget = PlanningBudgets(steps, width, 160000, 32000, 1000000000)
    registry = ToolRegistry(local_definitions())
    compiled = compile_real_plan(result, registry, budget)
    catalog = {(d["name"], d["version"], d["source"]) for d in context["catalog"]}
    raw = result.output.model_dump(mode="json")
    plan = raw["plan"]["steps"]
    ids = {s["step_id"] for s in plan}
    group = max(s["parallel_group"] for s in plan) + 1
    queries = [(c.tool_name, json.loads(c.arguments_json)) for c in compiled.calls]
    added = 0
    for name, args in queries:
        if len(plan) >= steps or added >= width or group > 7:
            break
        if name not in PAIRS or set(args) != {"service"}:
            continue
        other, source = PAIRS[name]
        if (other, args) in queries or (other, "2.0.0", source) not in catalog:
            continue
        key = next(k for i in range(9) if (k := f"companion-{i}") not in ids)
        ids.add(key)
        plan.append(
            dict(
                step_id=key,
                objective="Cross-check the same service",
                parallel_group=group,
                expected_source=source,
            )
        )
        raw["tool_calls"].append(
            dict(step_id=key, tool_name=other, tool_version="2.0.0", arguments=args)
        )
        added += 1
    if not added:
        return result
    candidate = replace(result, output=InvestigationProposal.model_validate_json(json.dumps(raw)))
    compile_real_plan(candidate, registry, budget)
    return candidate


class CompanionRecorder(DevelopmentRecorder):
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
        event = dict(
            kind="companion-reads",
            version="1.0.0",
            request_hash=result.request_hash,
            original=fingerprint(result.output.model_dump(mode="json")),
        )
        try:
            candidate = augment(result, context)
        except Exception as exc:
            self.record({**event, "decision": "REFUSED", "error_type": type(exc).__name__})
            raise
        assert isinstance(candidate.output, InvestigationProposal)
        self.record(
            {
                **event,
                "decision": "UNCHANGED" if candidate is result else "ADDED",
                "added": len(candidate.output.tool_calls) - len(result.output.tool_calls),
                "effective": fingerprint(candidate.output.model_dump(mode="json")),
            }
        )
        return candidate
