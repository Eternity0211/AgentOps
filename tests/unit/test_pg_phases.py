import json
from typing import Any

import pytest
from scripts.capture_pg_phases import BASE
from scripts.replay_pg_phases import OUTPUT, classify, project, replay


def test_round_trip_classification() -> None:
    rows = json.loads(OUTPUT.read_bytes())["results"]
    assert {k: classify(v) for k, v in rows.items()} == dict(
        normal="completed",
        occupied="pool_wait_timeout",
        **{"slow-query": "execute_timeout", "slow-release": "release_timeout"},
    )
    for row in rows.values():
        assert row["capacity"] == row["size"] == 5 and row["idle"] == 0
        assert row["classification"] == classify(row)
        assert row["elapsed_ns"] > 0


def test_no_inference_from_counter_or_timer_alone() -> None:
    row = json.loads(OUTPUT.read_bytes())["results"]["occupied"]
    for field in ("acquired", "phase", "outcome", "capacity", "size", "idle", "idle_after"):
        assert classify({k: v for k, v in row.items() if k != field}) == "unresolved"
    for field, value in (
        ("acquired", True),
        ("phase", "execute"),
        ("phase", "release"),
        ("phase", "setup"),
        ("outcome", "ok"),
        ("idle_after", 1),
        ("capacity", 6),
        ("idle", False),
    ):
        assert classify(dict(row, **{field: value})) == "unresolved"


def test_private_phase_replay() -> None:
    if not BASE.exists():
        pytest.skip("local Tempo captures unavailable")
    assert replay() == json.loads(OUTPUT.read_bytes())
    body: dict[str, Any] = json.loads((BASE / "occupied.json").read_bytes())
    key = json.loads((BASE / "index.json").read_bytes())["ids"]["occupied"]
    with pytest.raises(ValueError, match="unbound"):
        project(body, "0" * 32)
    span = body["batches"][0]["scopeSpans"][0]["spans"][0]
    span["attributes"].append(span["attributes"][0])
    with pytest.raises(ValueError, match="ambiguous"):
        project(body, key)
