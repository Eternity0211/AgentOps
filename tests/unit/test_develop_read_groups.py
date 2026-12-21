"""Independent, offline group-width and dependency fixtures."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.autonomous_diagnosis import investigate
from evaluation.generate_recall_development import ALERT, _observations
from evaluation.live_gateway import local_definitions
from evaluation.observation_snapshot import SnapshotReadAdapter
from evaluation.recall_script import plan, respond
from evaluation.structured_model import InvestigationProposal, StructuredResult, compile_real_plan
from scripts.develop_read_groups import DevelopmentRecorder, partition

from agentops_incident_commander.application import PlanningBudgets
from agentops_incident_commander.application.tool_gateway import ToolPayloadValidationError
from agentops_incident_commander.domain import InvalidDomainValueError, ToolRegistry


def proposal() -> dict[str, Any]:
    raw = plan({"prior_queries": []})
    for step in raw["plan"]["steps"]:
        step["parallel_group"] = 0
    return raw


def parse(raw: dict[str, Any]) -> InvestigationProposal:
    return InvestigationProposal.model_validate_json(json.dumps(raw))


def compile_reads(p: InvestigationProposal, wall: int = 160000) -> None:
    compile_real_plan(
        StructuredResult(p, 10, 10, None, "a" * 64, "b" * 64, 1, 15000),
        ToolRegistry(local_definitions()),
        PlanningBudgets(8, 4, wall, 32000, 1000000000),
    )


def test_overflow_and_wall_time() -> None:
    original = parse(proposal())
    with pytest.raises(InvalidDomainValueError, match="parallelism"):
        compile_reads(original)
    fixed = partition(original, 4)
    assert [s.parallel_group for s in fixed.plan.steps] == [0, 0, 0, 0, 1, 1, 1]
    assert fixed.tool_calls == original.tool_calls
    assert all(s.parallel_group == 0 for s in original.plan.steps)
    assert partition(fixed, 4) is fixed
    compile_reads(fixed)
    with pytest.raises(InvalidDomainValueError, match="wall-time"):
        compile_reads(fixed, 39999)


def test_dependency_barriers() -> None:
    raw = proposal()
    steps = raw["plan"]["steps"]
    steps[1]["depends_on"] = [steps[0]["step_id"]]
    steps[-1]["parallel_group"] = 2
    fixed = partition(parse(raw), 4)
    assert [s.parallel_group for s in fixed.plan.steps] == [0, 1, 1, 1, 1, 2, 3]
    assert fixed.plan.steps[1].depends_on == (steps[0]["step_id"],)
    steps[0]["parallel_group"] = 1
    with pytest.raises(InvalidDomainValueError, match="contradicts"):
        partition(parse(raw), 4)


@pytest.mark.parametrize("width", [0, 5, True])
def test_limits(width: int) -> None:
    with pytest.raises(InvalidDomainValueError):
        partition(parse(proposal()), width)


@pytest.mark.parametrize("issue", ["duplicate", "write", "scope", "missing"])
def test_refuse(issue: str) -> None:
    raw = proposal()
    calls = raw["tool_calls"]
    if issue == "duplicate":
        calls[2]["arguments"] = calls[0]["arguments"]
    elif issue == "write":
        calls[0]["tool_name"] = "rollback_service"
    elif issue == "scope":
        calls[0]["arguments"]["service"] = "foreign"
    else:
        calls.pop()
    with pytest.raises(ToolPayloadValidationError if issue == "scope" else ValueError):
        compile_reads(partition(parse(raw), 4))


def test_graph(tmp_path: Path) -> None:
    def transport(request: httpx.Request) -> httpx.Response:
        response = respond(request)
        body = response.json()
        message = body["choices"][0]["message"]
        if "plan" in json.loads(message["content"]):
            message["content"] = json.dumps(proposal())
        return httpx.Response(200, json=body)

    model = DevelopmentRecorder(tmp_path, httpx.MockTransport(transport))
    start = datetime(2026, 11, 1, tzinfo=UTC)
    end = start + timedelta(minutes=5)
    reads = _observations(start, 4492, "fault", "redis-timeout", 2)
    state, services = asyncio.run(
        investigate(
            model,
            "dev-partition",
            ALERT,
            tmp_path / "evidence",
            start,
            end,
            model.record,
            adapters={d.identity: SnapshotReadAdapter(d.name, reads) for d in local_definitions()},
            evaluation_at=end + timedelta(seconds=1),
        )
    )
    assert state.budgets.used_tool_calls == 7 and model.logical == 2
    assert services.gates[0].outcome.value == "PASS"
    event = next(e for e in model.events if e.get("kind") == "read-group-partition")
    assert event["decision"] == "SPLIT" and event["original"] != event["effective"]
    assert event["groups"] == [0, 0, 0, 0, 1, 1, 1]
