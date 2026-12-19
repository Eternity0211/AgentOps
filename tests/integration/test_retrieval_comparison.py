from __future__ import annotations

import pytest
from evaluation.compare_retrieval import GRID, Rankings, compare
from evaluation.retrieval_holdout import DEV, check_plan, sha
from evaluation.run_synthetic_retrieval import ROOT, frozen_bytes
from evaluation.select_retrieval import Selection, choose, select


def test_development_replay_matches_all_rankings() -> None:
    archived = Rankings.model_validate_json((DEV / "rankings.json").read_bytes())
    replay = compare(frozen_bytes(ROOT, "inputs/development.json"), GRID)
    assert replay.vector_version == archived.vector_version == "0.8.6"
    assert len(archived.runs) == 30
    for original, new in zip(archived.runs, replay.runs, strict=True):
        assert original.method == new.method
        for a, b in zip(original.predictions, new.predictions, strict=True):
            assert not a.failure and not b.failure
            assert a.model_copy(update={"latency_ns": b.latency_ns}) == b


def test_development_selection_and_source_freeze() -> None:
    plan = check_plan()
    selection = select((DEV / "rankings.json").read_bytes())
    assert plan.selection_sha256 == sha(DEV / "selection.json")
    assert selection == Selection.model_validate_json((DEV / "selection.json").read_bytes())
    assert plan.methods == selection.selected
    assert [(m.lexical_weight, m.threshold) for m in plan.methods] == [
        (1, 0.2),
        (0, 0.5),
        (0.75, 0.15),
    ]
    for key, value in (("failures", 1), ("safety_passed", False)):
        with pytest.raises(ValueError):
            choose(
                tuple(
                    t.model_copy(update={key: value}) if t.method.name == "hybrid" else t
                    for t in selection.trials
                )
            )
