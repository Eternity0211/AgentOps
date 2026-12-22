"""Compare metrics-only and intact scripted plans on independent development data."""

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation import recall_model_arm as arm
from evaluation.generate_recall_development import generate
from evaluation.recall_script import plan, respond
from evaluation.replay_recall_graph import PINS
from evaluation.structured_model import InvestigationProposal, StructuredResult
from scripts.develop_companion_reads import (
    CompanionRecorder,
    augment,
    check_initial_plan,
    paired_order,
)
from scripts.develop_read_groups import DevelopmentRecorder


def subset(raw: dict[str, Any], indices: list[int]) -> dict[str, Any]:
    raw["plan"]["steps"] = [raw["plan"]["steps"][i] for i in indices]
    raw["tool_calls"] = [raw["tool_calls"][i] for i in indices]
    return raw


def scripted(request: httpx.Request) -> httpx.Response:
    body = respond(request).json()
    message = body["choices"][0]["message"]
    raw = json.loads(message["content"])
    if "plan" in raw and len(raw["tool_calls"]) == 7:
        message["content"] = json.dumps(subset(raw, [0, 2, 4]))
    return httpx.Response(200, json=body)


def fixture(indices: list[int]) -> tuple[StructuredResult, dict[str, Any]]:
    raw = subset(plan({"prior_queries": []}), indices)
    proposal = InvestigationProposal.model_validate_json(json.dumps(raw))
    return StructuredResult(proposal, 10, 10, None, "a" * 64, "b" * 64, 1, 15000), dict(
        environment="local",
        read_only=True,
        prior_queries=[],
        prior_tool_queries=[],
        budgets=dict(steps=8, calls=12, parallelism=4),
        catalog=[
            dict(name="query_logs", version="2.0.0", source="LOG"),
            dict(name="query_metrics", version="2.0.0", source="METRIC"),
        ],
    )


def test_companions() -> None:
    result, ctx = fixture([1, 2])
    ctx["budgets"]["calls"] = 3
    candidate = augment(result, ctx)
    assert isinstance(candidate.output, InvestigationProposal)
    calls = candidate.output.model_dump(mode="json")["tool_calls"]
    assert len(calls) == 3 and calls[-1]["tool_name"] == "query_metrics"
    assert calls[-1]["arguments"] == calls[0]["arguments"]
    assert augment(candidate, ctx) is candidate
    paired, ctx = fixture([0, 1])
    assert augment(paired, ctx) is paired
    change: dict[str, Any]
    for change in (dict(catalog=[]), dict(prior_queries=["prior"]), dict(prior_tool_queries=[{}])):
        assert augment(result, {**ctx, **change}) is result
    with pytest.raises(ValueError, match="read-only"):
        augment(result, {**ctx, "read_only": False})
    ctx["budgets"]["steps"] = 1
    with pytest.raises(ValueError):
        augment(result, ctx)


def test_schedule_and_audit() -> None:
    for ids in ([], ["a"], ["a", "a"]):
        with pytest.raises(ValueError):
            paired_order(ids)
    assert paired_order(["a", "b"]) == [
        ("a", DevelopmentRecorder),
        ("a", CompanionRecorder),
        ("b", CompanionRecorder),
        ("b", DevelopmentRecorder),
    ]
    event = dict(kind="read-group-partition", effective="a", request_hash="b")
    with pytest.raises(ValueError, match="missing"):
        check_initial_plan([event], [event])
    with pytest.raises(ValueError, match="different"):
        check_initial_plan(
            [event], [event, dict(kind="companion-reads", original="c", request_hash="b")]
        )


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.anyio
async def test_paired(full: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime, score = tmp_path / "runtime", tmp_path / "score"
    generate(runtime, score)
    pins = json.loads(PINS.read_bytes())
    entries = {row["instance_id"]: row for row in pins["index"]}
    paired: dict[tuple[str, str], dict[str, Any]] = {}
    for identity, recorder in paired_order([row["instance_id"] for row in pins["index"]]):

        def factory(
            key: str,
            root: Path,
            transport: httpx.MockTransport,
            cls: type[DevelopmentRecorder] = recorder,
        ) -> DevelopmentRecorder:
            return cls(root, transport)

        monkeypatch.setattr(arm, "Recorder", factory)
        paired[recorder.__name__, identity] = await arm.run_case(
            runtime / "inputs" / f"{identity}.json",
            entries[identity]["input_hash"],
            "controlled-graph",
            tmp_path / recorder.__name__,
            hashlib.sha256(PINS.read_bytes()).hexdigest(),
            key="offline",
            transport=httpx.MockTransport(respond if full else scripted),
        )
    results = [
        paired[cls.__name__, identity]
        for cls in (DevelopmentRecorder, CompanionRecorder)
        for identity in entries
    ]
    assert len(results) == 60
    assert all(r["status"] == "SUCCEEDED" for r in results), [r.get("error_type") for r in results]
    labels = (score / "labels.json").read_bytes()
    assert hashlib.sha256(labels).hexdigest() == pins["labels_sha256"]
    causes = {r["instance_id"]: r["expected_root_cause"] for r in json.loads(labels)}
    assert len(causes) == 30 and sum(bool(v) for v in causes.values()) == 18
    for base, extra in zip(results[:30], results[30:], strict=True):
        assert base["instance_id"] == extra["instance_id"]
        cause = causes[base["instance_id"]]
        if full:
            assert base["phase"] == extra["phase"]
            assert base["usage"]["reads"] == extra["usage"]["reads"] - 1
            assert base["rounds"] == extra["rounds"]
        else:
            assert base["phase"] == "HUMAN_HANDOFF" and base["usage"]["reads"] == 3
        assert extra["phase"] == ("COMPLETE" if cause else "HUMAN_HANDOFF")
        assert extra["usage"]["reads"] == (7 if full else 5) + len(extra["rounds"])
        passed = [
            c["candidate_id"] for c in extra["rounds"][-1]["candidates"] if c["outcome"] == "PASS"
        ]
        assert passed == ([cause] if cause else [])

        def journal(cls: type[DevelopmentRecorder], identity: str) -> list[dict[str, Any]]:
            path = tmp_path / cls.__name__ / "controlled-graph" / identity / "events.jsonl"
            return [json.loads(line) for line in path.read_bytes().splitlines()]

        baseline = journal(DevelopmentRecorder, base["instance_id"])
        treatment = journal(CompanionRecorder, extra["instance_id"])
        check_initial_plan(baseline, treatment)
        events = [e for e in treatment if e.get("kind") == "companion-reads"]
        assert [e["added"] for e in events] == [1 if full else 3] + [0] * (len(extra["rounds"]) - 1)
        assert events[0]["original"] != events[0]["effective"]
        for result in (base, extra):
            assert all(not c["unresolved"] for row in result["rounds"] for c in row["candidates"])

    assert sum(r["usage"]["reads"] for r in results[:30]) == (216 if full else 90)
    assert sum(r["usage"]["reads"] for r in results[30:]) == (246 if full else 186)
    assert {r["instance_id"] for r in results[:30]} == set(causes)
