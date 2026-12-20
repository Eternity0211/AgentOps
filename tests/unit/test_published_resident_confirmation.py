"""Offline publication checks. No injection or provider access."""

import hashlib
import json
from typing import Any

import pytest
from evaluation.resident_confirmation import ARCHIVE, DEVELOPMENT, PLAN, compare, distinct, verify
from evaluation.score_resident_cohort import Pair

RESULT = PLAN.with_name("result.json")
FREEZE = "671a8e437b8fa139c2300c7a9fe71389911acd69"


def parse(rows: list[dict[str, Any]]) -> list[Pair]:
    return [Pair.model_validate_json(json.dumps(row)) for row in rows]


def rescore(report: dict[str, Any]) -> dict[str, Any]:
    original = parse(report["shared_capture"])
    distinct(original, parse(json.loads(DEVELOPMENT.read_bytes())["pairs"]))
    updated = []
    for row, changes in zip(report["shared_capture"], report["v2_decisions"], strict=True):
        if set(changes) != {"control", "fault"} or any(
            set(values) != {"outcome", "reasons"} for values in changes.values()
        ):
            raise ValueError("unexpected modification to paired inputs")
        updated.append(row | {arm: row[arm] | fields for arm, fields in changes.items()})
    return compare(original, parse(updated))


def test_public_scores_and_protocol() -> None:
    report = json.loads(RESULT.read_bytes())
    dispatch = report.pop("dispatch")
    assert dispatch["revision"] == FREEZE
    assert dispatch["plan"] == hashlib.sha256(PLAN.read_bytes()).hexdigest()
    assert rescore(report) == report


@pytest.mark.parametrize("case", ["short", "changed", "reuse"])
def test_no_published_sample_substitution(case: str) -> None:
    report = json.loads(RESULT.read_bytes())
    if case == "short":
        report["v2_decisions"].pop()
    elif case == "changed":
        report["v2_decisions"][0]["control"]["references"] = 0
    else:
        report["shared_capture"][0]["fault"]["incident_digest"] = json.loads(
            DEVELOPMENT.read_bytes()
        )["pairs"][0]["fault"]["incident_digest"]
    with pytest.raises(ValueError):
        rescore(report)


@pytest.mark.anyio
async def test_private_replay() -> None:
    if not ARCHIVE.exists():
        pytest.skip("local artifact archive unavailable")
    assert await verify(ARCHIVE) == json.loads(RESULT.read_bytes())
