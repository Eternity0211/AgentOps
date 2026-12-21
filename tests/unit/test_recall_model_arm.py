"""Exercise the provider interface with development observations only."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.generate_recall_development import ALERT, _observations
from evaluation.observation_snapshot import write_snapshot
from evaluation.recall_model_arm import Arm, Recorder, run_case
from evaluation.recall_script import respond
from evaluation.score_recall_batch import audit
from evaluation.structured_model import ModelPurpose, StructuredModelFailure

IDENTITY = "instance-abcdef1234567890"


@pytest.fixture
def input_file(tmp_path: Path) -> tuple[Path, str]:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    path = tmp_path / f"{IDENTITY}.json"
    digest = write_snapshot(
        path,
        IDENTITY,
        start,
        start + timedelta(minutes=5),
        _observations(start, 2001, "fault", "memory-leak", 0),
        ALERT,
    )
    return path, digest


def execute(
    inputs: tuple[Path, str], root: Path, mode: Arm, handler: Any = respond
) -> dict[str, Any]:
    return asyncio.run(
        run_case(
            *inputs, mode, root, "a" * 64, key="offline", transport=httpx.MockTransport(handler)
        )
    )


def test_matched_arms(input_file: tuple[Path, str], tmp_path: Path) -> None:
    single = execute(input_file, tmp_path, "single-agent")
    graph = execute(input_file, tmp_path, "controlled-graph")
    assert single["rounds"][0] == graph["rounds"][0]
    assert single["rounds"][0]["candidates"][0]["reasons"] == ["MISSING_EVIDENCE_DECLARED"]
    assert single["phase"] == "HUMAN_HANDOFF"
    assert graph["phase"] == "COMPLETE"
    final = graph["rounds"][1]["candidates"][0]
    assert final["outcome"] == "PASS" and len(final["cited"]) == 3 and not final["unresolved"]
    for result, calls, reads in ((single, 2, 7), (graph, 4, 8)):
        assert result["transport_kind"] == "MOCK"
        assert result["usage"] == dict(
            logical=calls,
            physical=calls,
            reads=reads,
            input_tokens=calls,
            output_tokens=calls,
            estimated_nanousd=calls * 1500,
            unknown_references=0,
        )
        directory = tmp_path / result["mode"] / IDENTITY
        assert json.loads((directory / "result.json").read_bytes()) == result
        journal = (directory / "events.jsonl").read_text()
        assert "Synthetic signals only" not in journal
        assert "offline" not in journal
    with pytest.raises(FileExistsError):
        execute(input_file, tmp_path, "single-agent")


def test_timeout(input_file: tuple[Path, str], tmp_path: Path) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private-marker")

    result = execute(input_file, tmp_path, "controlled-graph", timeout)
    assert result["status"] == "FAILED"
    assert result["usage"]["physical"] == 1
    assert result["usage"]["estimated_nanousd"] is None
    assert "private-marker" not in json.dumps(result)


def test_unknown_reference_even_after_repair(input_file: tuple[Path, str], tmp_path: Path) -> None:
    def fabricated(request: httpx.Request) -> httpx.Response:
        response = respond(request)
        data = response.json()
        message = data["choices"][0]["message"]
        report = json.loads(message["content"])
        if "candidates" in report:
            report["candidates"][0]["supporting_evidence_ids"] = ["invented"]
            message["content"] = json.dumps(report)
        return httpx.Response(200, json=data)

    result = execute(input_file, tmp_path, "single-agent", fabricated)
    assert result["usage"]["unknown_references"] == 2
    assert result["usage"]["physical"] == 3
    assert result["phase"] == "HUMAN_HANDOFF"
    assert result["rounds"][0]["candidates"] == []


def test_no_dispatch_on_tamper(input_file: tuple[Path, str], tmp_path: Path) -> None:
    input_file[0].write_bytes(b"{}")
    with pytest.raises(ValueError, match="hash"):
        execute(input_file, tmp_path, "single-agent")
    assert not (tmp_path / "single-agent").exists()


def test_model_limits(tmp_path: Path) -> None:
    model = Recorder("offline", tmp_path, httpx.MockTransport(respond))
    with pytest.raises(ValueError, match="refused"):
        model.invoke(ModelPurpose.REMEDIATE, {})
    model.logical = 4
    with pytest.raises(ValueError, match="refused"):
        model.invoke(ModelPurpose.PLAN, {})
    assert not model.events
    model.logical = 0
    model._calls = 6
    with pytest.raises(StructuredModelFailure, match="MODEL_CALL_BUDGET_EXHAUSTED"):
        model.invoke(ModelPurpose.PLAN, {})
    assert not model.events


@pytest.mark.parametrize("usage", [None, [], {}, False, "invalid"])
@pytest.mark.parametrize("fail_at", [1, 2])
def test_bad_usage_retained_once(
    input_file: tuple[Path, str], tmp_path: Path, usage: object, fail_at: int
) -> None:
    count = 0

    def malformed(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        if count == fail_at:
            return httpx.Response(200, json={"usage": usage, "message": "private-marker"})
        return respond(request)

    result = execute(input_file, tmp_path, "controlled-graph", malformed)
    assert result["status"] == "FAILED"
    assert count == result["usage"]["physical"] == fail_at
    assert result["usage"]["estimated_nanousd"] is None
    audit(tmp_path, result)
    raw = (tmp_path / "controlled-graph" / IDENTITY / "events.jsonl").read_text()
    assert "private-marker" not in raw
    events = [json.loads(line) for line in raw.splitlines()]
    assert [e["status"] for e in events if e.get("call_number") == fail_at] == ["STARTED", "FAILED"]
