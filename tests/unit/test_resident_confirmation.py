"""Pre-dispatch isolation, paired scoring and single-use checks."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from evaluation import resident_confirmation as rc
from evaluation.resident_gate import ResidentRule
from evaluation.run_resident_cohort import SCHEDULE
from evaluation.score_resident_cohort import Pair


def fixtures() -> list[Pair]:
    return [
        Pair.model_validate_json(json.dumps(p))
        for p in json.loads(rc.DEVELOPMENT.read_bytes())["pairs"]
    ]


def test_binding() -> None:
    plan = json.loads(rc.PLAN.read_bytes())
    assert hashlib.sha256(Path(rc.__file__).read_bytes()).hexdigest() == plan["runner_sha256"]
    assert plan["pairs"] == [list(p) for p in SCHEDULE]
    assert plan["limits"]["provider_calls"] == 0
    assert [rule.value for rule in ResidentRule] == [plan["baseline"], plan["candidate"]]


def test_no_reuse_or_substitution() -> None:
    rows = fixtures()
    with pytest.raises(ValueError):
        rc.distinct(rows, rows)
    changed = rows.copy()
    changed[1] = rows[1].model_copy(update={"digest": "1" * 64})
    with pytest.raises(ValueError):
        rc.compare(rows, changed)
    changed[1] = rows[1].model_copy(
        update={"fault": rows[1].fault.model_copy(update={"elapsed_ms": 123})}
    )
    with pytest.raises(ValueError):
        rc.compare(rows, changed)


def test_losses_and_null_precision() -> None:
    rows = fixtures()
    assert rc.compare(rows, rows)["recall"]["paired_bootstrap95"] == [0, 0]
    changed = [
        p.model_copy(
            update={
                "fault": p.fault.model_copy(
                    update={"outcome": "FAIL", "reasons": ("MISSING_EVIDENCE_DECLARED",)}
                )
            }
        )
        for p in rows
    ]
    result = rc.compare(rows, changed)
    assert result["recall"]["losses"] == 3
    assert result["recall"]["delta"] == -0.75
    assert result["metrics"]["precision"]["v2"]["wilson95"] is None
    with pytest.raises(ValueError):
        rc.compare(changed, rows)


def test_single_use_even_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "ARCHIVE", tmp_path / "run")
    monkeypatch.setattr(rc, "preflight", lambda: "revision")
    mock = Mock(side_effect=TimeoutError())
    monkeypatch.setattr(rc, "run", mock)
    with pytest.raises(TimeoutError):
        rc.dispatch()
    with pytest.raises(FileExistsError):
        rc.dispatch()
    mock.assert_called_once()


@pytest.mark.parametrize("index", [2, 3, 6, 7])
def test_preflight_drift(index: int, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = json.loads(rc.PLAN.read_bytes())
    values = ["revision"] * 3 + [plan["base"], "", "", plan["image"], plan["image"]]
    values[index] = "wrong"
    monkeypatch.setattr(rc, "command", Mock(side_effect=values))
    with pytest.raises(ValueError):
        rc.preflight()
