import json

import pytest
from scripts.capture_memory_repeats import ROOT, digest
from scripts.replay_memory_repeats import (
    OUTPUT,
    PRIOR,
    cost,
    register,
    replay,
    summarize,
)


def test_bad_intervals() -> None:
    row = dict(probe_start_lag_ns=[1] * 6, probe_end_lag_ns=[4] * 6)
    assert cost(row) == 18
    for ends in ([4] * 5, [0] + [4] * 5):
        with pytest.raises(ValueError, match="interval"):
            cost(dict(row, probe_end_lag_ns=ends))


def test_schedule_and_pairing() -> None:
    data = json.loads(OUTPUT.read_bytes())
    assert digest() == data["plan_sha256"]
    rounds = data["rounds"]
    assert summarize(rounds) == data["summary"]
    assert data["summary"]["extra_reads"] == 36
    for incomplete in (rounds[:-1], [rounds[0], rounds[0], rounds[2]], rounds[::-1]):
        with pytest.raises(ValueError, match="schedule"):
            summarize(incomplete)
    for name in ("baseline", "memory-leak"):
        assert sum(data["summary"]["paired_retention"][name].values()) == 3
    for r in rounds:
        for name in ("release", "rebound"):
            assert r["controls"][name]["choice"] == "handoff"
        for row in r["windows"].values():
            assert len(row["rss"]) == 6
            assert row["process_delta"] == row["rss"][-1] - row["rss"][0]
    first = rounds[0]["windows"]["memory-leak"]
    assert first["outer_choice"] == "continuous-retention"
    assert first["choice"] == "handoff"
    assert first["process_delta"] < first["retained_growth"] <= first["outer_delta"]


def test_repeat_archive() -> None:
    if not PRIOR.exists() or not ROOT.exists():
        pytest.skip("private archives unavailable")
    seen: set[str] = set()
    register(PRIOR, seen)
    with pytest.raises(ValueError, match="repeated"):
        register(PRIOR, seen)
    assert replay() == json.loads(OUTPUT.read_bytes())
