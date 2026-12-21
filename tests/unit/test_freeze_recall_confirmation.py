"""Verify the input freeze without running diagnosis on held-out data."""

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation import freeze_recall_confirmation as cohort
from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS
from evaluation.generate_recall_development import ALERT, CONTROLS

START = datetime(2026, 12, 10, tzinfo=UTC)


def test_regenerate(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    score = tmp_path / "score"
    expected = json.loads(cohort.PIN.read_bytes())
    assert cohort.freeze(runtime, score) == expected
    assert expected["prior_count"] == 377
    assert expected["required_fault_pairs"] == 103
    assert expected["faults"] == 120 and expected["controls"] == 80
    assert {p.name for p in runtime.iterdir()} == {"inputs", "index.json"}
    index = json.loads((runtime / "index.json").read_bytes())
    assert index == expected["index"]
    assert len({row["instance_id"] for row in index}) == 200
    assert len({row["input_hash"] for row in index}) == 200
    for row in index:
        path = runtime / "inputs" / (row["instance_id"] + ".json")
        snapshot = json.loads(path.read_bytes())
        assert snapshot["alert"] == ALERT
        assert not any(
            token in path.read_text()
            for token in ("expected_", "stratum", "variant", *FAULT_TARGETS)
        )
    labels = json.loads((score / "labels.json").read_bytes())
    assert Counter(row["stratum"] for row in labels) == {
        name: 20 for name in (*FAULT_TARGETS, *CONTROLS)
    }
    assert [row["instance_id"] for row in labels] == [row["instance_id"] for row in index]


def test_disjoint_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="separate"):
        cohort.freeze(tmp_path / "inputs", tmp_path / "inputs" / "score")


def test_overlap_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned = json.loads(cohort.PIN.read_bytes())["index"][0]
    monkeypatch.setattr(
        cohort,
        "prior_cases",
        lambda: [
            {**pinned, "instance_id": "other", "input_hash": "other", "observable": "duplicate"}
        ],
    )
    monkeypatch.setattr(cohort, "observable", lambda _: "duplicate")
    with pytest.raises(ValueError, match="overlapping observable"):
        cohort.freeze(tmp_path / "inputs", tmp_path / "score")


@pytest.mark.parametrize("variant", range(20))
def test_matched_rebound(variant: int) -> None:
    fault = cohort.observations(START, "fault", "memory-leak", variant)
    control = cohort.observations(START, "counter-evidence", None, variant)
    shifted = cohort.observations(START + timedelta(days=1), "fault", "memory-leak", variant)
    assert cohort.observable(fault) == cohort.observable(shifted)
    assert cohort.observable(fault) != cohort.observable(control)
    for reads in (fault, control):
        output = reads["query_traces:order"]["output"]
        rows = json.loads(output["summary"])
        series = rows[0].pop("memory")["readings"]
        metric = json.loads(reads["query_metrics:order"]["output"]["summary"])[0]
        assert series[-1]["retained_bytes"] == metric["memory_retained_bytes"]
        assert series[-1]["unix_second"] == metric["unix_second"] < START.timestamp() + 300
        assert series[3]["phase"] == "AFTER"
        assert (series[3]["retained_bytes"] < series[2]["retained_bytes"]) == (reads is control)
        output["summary"] = json.dumps(rows)
    assert fault == control
