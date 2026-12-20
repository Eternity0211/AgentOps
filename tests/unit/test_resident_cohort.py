"""Verify the published development score and fail-closed cohort handling."""

import json
import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest
from evaluation import run_resident_cohort as runner
from evaluation.score_resident_cohort import Pair, score

REPORT = Path(__file__).resolve().parents[2] / "evaluation/recall_development/resident-v1.json"


def archived() -> list[Pair]:
    return [
        Pair.model_validate_json(json.dumps(row))
        for row in json.loads(REPORT.read_bytes())["pairs"]
    ]


def test_published_score() -> None:
    assert score(archived()) == json.loads(REPORT.read_bytes())


@pytest.mark.parametrize(
    "case", ["missing", "order", "repeat", "reference", "duplicate-arm", "growth"]
)
def test_invalid_cohort(case: str) -> None:
    pairs = archived()
    first = pairs[0]
    if case == "missing":
        pairs.pop()
    elif case == "order":
        pairs.reverse()
    elif case == "repeat":
        pairs[0] = first.model_copy(update={"run": pairs[1].run})
    elif case == "reference":
        pairs[0] = first.model_copy(
            update={"fault": first.fault.model_copy(update={"references": 2})}
        )
    elif case == "duplicate-arm":
        pairs[0] = first.model_copy(update={"fault": first.control})
    else:
        pairs[0] = first.model_copy(
            update={
                "fault": first.fault.model_copy(
                    update={"outcome": "PASS", "reasons": (), "anonymous_delta_bytes": 0}
                )
            }
        )
    with pytest.raises(ValueError, match="inconsistent"):
        score(pairs)


def test_failed_acquisition_remains_in_denominator() -> None:
    pairs = archived()
    missing = pairs[0].fault.model_copy(
        update={
            "outcome": "UNAVAILABLE",
            "reasons": (),
            "references": 0,
            "elapsed_ms": None,
            "anonymous_delta_bytes": None,
            "incident_digest": None,
            "successful_requests": 0,
            "trace_readings": 0,
            "retained_delta_bytes": None,
        }
    )
    pairs[0] = pairs[0].model_copy(update={"acquisition_failed": True, "fault": missing})
    result = score(pairs)
    assert result["failed_pairs"] == 1
    assert result["recall"]["denominator"] == 4
    assert result["fault_elapsed_ms"]["missing"] == 1


@pytest.mark.parametrize("restored", [True, False])
def test_injection_failure_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restored: bool
) -> None:
    def fail(pair: Path, **kwargs: object) -> None:
        pair.mkdir()
        (pair / "summary.json").write_text(
            json.dumps(
                {
                    "failure": "TimeoutError",
                    "run": "failed",
                    "cleanup_exit": 0,
                    "restored_version": "1.0.0",
                    "after_cleanup": 200 if restored else 500,
                }
            )
        )
        raise TimeoutError()

    capture = Mock(side_effect=fail)
    monkeypatch.setattr(runner, "capture", capture)
    root = tmp_path / "run"
    if restored:
        runner.run(root)
        assert capture.call_count == 4
        assert len({c.args[0] for c in capture.call_args_list}) == 4
    else:
        with pytest.raises(TimeoutError):
            runner.run(root)
        assert capture.call_count == 1
    with pytest.raises(FileExistsError):
        runner.run(root)


@pytest.mark.anyio
async def test_archived_evidence_replay(tmp_path: Path) -> None:
    from evaluation.score_resident_cohort import replay

    root = REPORT.parents[2] / "artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0"
    if not root.exists():
        pytest.skip("private raw development archive unavailable")
    assert await replay(root) == json.loads(REPORT.read_bytes())
    clone = tmp_path / "copy"
    shutil.copytree(root, clone)
    audit = next((clone / "pair-1").glob("dev-*/audit.jsonl"))
    lines = audit.read_bytes().splitlines()
    gate = json.loads(lines[-1])
    gate["evidence_ids"][0] = "missing"
    audit.write_bytes(b"\n".join([*lines[:-1], json.dumps(gate).encode()]))
    with pytest.raises(ValueError, match="inconsistent"):
        await replay(clone)
