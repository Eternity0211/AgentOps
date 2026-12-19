from __future__ import annotations

import json
import statistics
import subprocess
from pathlib import Path

import pytest
from evaluation.retrieval_holdout import HOLDOUT, PLAN
from evaluation.score_retrieval_holdout import paired, summarize


def test_family_bootstrap_keeps_repeated_queries_paired() -> None:
    result = paired(
        ["a", "a", "b", "b"],
        {"lexical": [0.0, 0.0, 1.0, 1.0], "hybrid": [1.0, 1.0, 2.0, 2.0]},
        statistics.fmean,
        271828,
        1000,
    )
    assert result.families == 2
    diff = result.differences_from_lexical["hybrid"]
    assert diff.lower == diff.upper == diff.value == 1.0


def test_holdout_summary_reproduces_without_retrieval() -> None:
    revision = (HOLDOUT / "revision.txt").read_text("ascii").strip()
    assert revision == "2d3b863b5231b411ed8a891de5cd8b2260136792"
    assert (
        subprocess.check_output(["git", "show", f"{revision}:{PLAN.as_posix()}"], timeout=15)
        == PLAN.read_bytes()
    )
    result = summarize(HOLDOUT / "rankings.json")
    assert result.model_dump(mode="json") == json.loads((HOLDOUT / "summary.json").read_bytes())
    assert result.accepted
    for report, count, false_matches in zip(result.reports, (18, 2, 22), (0, 0, 2), strict=True):
        assert report.safety_passed and report.failures == 0
        assert (report.answerable, report.empty) == (20, 8)
        assert sum(bool(g) for q in report.queries for g in q.returned_grades) == count
        assert report.mean.recall_5 == pytest.approx(count / 60)
        assert sum(q.false_match for q in report.queries) == false_matches
        assert sum(q.abstained for q in report.queries) == 8 - false_matches
    assert result.intervals["recall_5"].families == 5
    assert result.intervals["false_match"].families == 2
    assert result.intervals["latency_ns_median"].families == 7
    assert result.intervals["recall_5"].differences_from_lexical["hybrid"].lower == 0


def test_reject_holdout_method_drift(tmp_path: Path) -> None:
    data = json.loads((HOLDOUT / "rankings.json").read_bytes())
    data["runs"][0]["method"]["threshold"] = 0.99
    path = tmp_path / "changed.json"
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="method drift"):
        summarize(path)
