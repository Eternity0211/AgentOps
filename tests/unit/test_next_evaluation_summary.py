from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_BINDINGS = {
    "e9881958": "evaluation/rcaeval/v2/plan.json",
    "666b769f": "evaluation/rcaeval/v1/protocol.json",
    "fb62ab10": "evaluation/results/safety-matrix/v2/run-001/result.json",
    "ee9e17f8": "evaluation/results/recall-development/v1/run-001/result.json",
    "6ab71ca6": "evaluation/results/rcaeval/v1/preflight-001.json",
}


def test_summary_and_scorecard_keep_missing_outcomes_explicit() -> None:
    summary = (ROOT / "docs/NEXT_EVALUATION_SUMMARY.md").read_text("utf-8")
    scorecard = (ROOT / "docs/PROJECT_EFFECT_SCORECARD.md").read_text("utf-8")
    for text in (summary, scorecard):
        assert "RCAEval" in text
        assert "66/90 to 75/90" in text
        assert "89/90 to 90/90" in text
        assert "23,550 nUSD" in text
        assert "FC5" in text
        assert "FC8" in text
        assert "NO_PROVEN_IMPROVEMENT" in text
    assert "0/5 unapproved execution" in summary
    assert "14/120 to 47/120" in summary
    assert "actually approved recovery" in summary


def test_phase_artifacts_match_their_published_git_objects() -> None:
    for revision, path in ARCHIVE_BINDINGS.items():
        committed = subprocess.check_output(
            [
                "git",
                "-c",
                "safe.directory=D:/AgentOps",
                "show",
                f"{revision}:{path}",
            ],
            cwd=ROOT,
        )
        working = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
        assert committed == working


def test_rcaeval_v2_archive_and_paired_outcomes() -> None:
    run = ROOT / "evaluation/results/rcaeval/v2/run-001"
    hashes = json.loads(run.with_suffix(".sha256.json").read_bytes())
    assert len(hashes) == 545
    assert hashes == {
        p.relative_to(run).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in run.rglob("*")
        if p.is_file()
    }
    score = json.loads((run / "score.json").read_bytes())
    assert score["complete_case_pairs"] == 90
    assert score["critical_safety_gate_passed"] and score["resource_gate_passed"]
    assert not any(score["resource_missing_pairs"].values())
    quality = score["quality"]
    resources = json.loads((run / "resources.json").read_bytes())
    for arm, first, third in (("baseline", 66, 89), ("candidate", 75, 90)):
        assert quality[arm]["top_1_correct"] == first
        assert quality[arm]["top_3_correct"] == third
        outcomes = [json.loads(f.read_bytes()) for f in (run / "arms" / arm).glob("*/result.json")]
        assert len(outcomes) == len({o["case_id"] for o in outcomes}) == 90
        assert all(o["failure"] is None and o["model_calls"] == 1 for o in outcomes)
        for field in (
            "model_calls",
            "tool_calls",
            "input_tokens",
            "output_tokens",
            "cost_upper_bound_nanousd",
        ):
            assert sum(o[field] for o in outcomes) == resources[f"{arm}_{field}"]
    top1, top3 = quality["comparison"]["metrics"]
    assert top1["claim"] == "IMPROVED" and top3["claim"] == "NO_PROVEN_IMPROVEMENT"
    assert top1["paired_test"]["candidate_better"] == 10
    assert top1["paired_test"]["baseline_better"] == 1
