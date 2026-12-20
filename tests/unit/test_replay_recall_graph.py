"""Verify all bounded scripted development decisions after completing both arms."""

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from evaluation.generate_recall_development import generate
from evaluation.recall_script import diagnose
from evaluation.replay_recall_graph import PINS, run


def test_bounded_graph(tmp_path: Path) -> None:
    data, score, archive = tmp_path / "runtime", tmp_path / "scoring", tmp_path / "run"
    generate(data, score)
    results = asyncio.run(run(data, archive))
    assert len(results) == 60
    assert results == [
        json.loads(line) for line in PINS.with_name("graph-v1.jsonl").read_text().splitlines()
    ]
    labels = (score / "labels.json").read_bytes()
    assert hashlib.sha256(labels).hexdigest() == json.loads(PINS.read_bytes())["labels_sha256"]
    by_id = {label["instance_id"]: label for label in json.loads(labels)}
    assert {(r["instance_id"], r["max_replans"]) for r in results} == {
        (key, arm) for key in by_id for arm in (0, 1)
    }
    for baseline, candidate in zip(results[::2], results[1::2], strict=True):
        assert baseline["instance_id"] == candidate["instance_id"]
        assert baseline["rounds"][0] == candidate["rounds"][0]
    for result in results:
        label = by_id[result["instance_id"]]
        cause = label["expected_root_cause"]
        ambiguous = label["stratum"] in ("counter-evidence", "memory-leak")
        extra = bool(result["max_replans"] and ambiguous)
        assert result["reads"] == 7 + extra and result["calls"] == 2 + 2 * extra
        rounds = result["rounds"]
        assert len(rounds) == 1 + extra
        if ambiguous:
            assert rounds[0] == [
                dict(
                    candidate="memory-leak",
                    outcome="FAIL",
                    reasons=["MISSING_EVIDENCE_DECLARED"],
                    references=2,
                )
            ]
        if cause and (cause != "memory-leak" or extra):
            assert result["phase"] == "COMPLETE"
            assert rounds[-1] == [
                dict(candidate=cause, outcome="PASS", reasons=[], references=3 if extra else 2)
            ]
        else:
            assert result["phase"] == "HUMAN_HANDOFF"
            if extra or not ambiguous:
                assert rounds[-1] == []
    with pytest.raises(FileExistsError):
        asyncio.run(run(data, archive))


def test_corrupt_input_retained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pins = tmp_path / "pins.json"
    pins.write_text(json.dumps({"index": json.loads(PINS.read_bytes())["index"][:1]}))
    monkeypatch.setattr("evaluation.replay_recall_graph.PINS", pins)
    results = asyncio.run(run(tmp_path / "missing", tmp_path / "run"))
    assert len(results) == 2 and all(r["phase"] == "FAILED" for r in results)


def test_incomplete_trace_never_clears_gap() -> None:
    context = {
        "incident_id": "example",
        "evidence_ids": ["m", "l", "t"],
        "observations": [
            {"id": eid, "source": source, "summary": json.dumps([{"service": "order", **values}])}
            for eid, source, values in (
                ("m", "metrics", {"memory_retained_bytes": 110000000}),
                ("l", "logs", {"event": "request_failed"}),
                ("t", "traces", {"memory": {}}),
            )
        ],
    }
    assert diagnose(context)["disposition"] == "HUMAN_HANDOFF"
    context["evidence_ids"] = ["m", "l"]
    assert diagnose(context)["candidates"][0]["missing_evidence"]
