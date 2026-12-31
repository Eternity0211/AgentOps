import json
from pathlib import Path

import pytest
from scripts.aligned_memory import OUTPUT, compare, report


def test_observation_bounds() -> None:
    rows = json.loads(OUTPUT.read_bytes())["archive"]["cases"]["growth"]
    for change in (
        dict(sample_start=rows[0]["end"] - 1),
        dict(sample_end=rows[1]["start"]),
        dict(anonymous_bytes=0),
    ):
        with pytest.raises(ValueError, match="gap"):
            compare([dict(rows[0], **change), *rows[1:]], 2**63 - 1)
    with pytest.raises(ValueError, match="gap"):
        compare(rows, rows[-1]["sample_end"])
    with pytest.raises(ValueError, match="six"):
        compare(rows[:-1], 2**63 - 1)


def test_release_and_rebound_with_favorable_growth() -> None:
    data = json.loads(OUTPUT.read_bytes())
    cases = data["archive"]["cases"]
    for name, rows in cases.items():
        assert compare(rows, 2**63 - 1) == data["controls"][name]
        expected = "continuous-retention" if name == "growth" else "handoff"
        assert data["controls"][name]["choice"] == expected
        boosted = [*rows[:-1], dict(rows[-1], anonymous_bytes=rows[0]["anonymous_bytes"] + 10**7)]
        assert compare(boosted, 2**63 - 1)["choice"] == expected
    assert (
        cases["growth"][-1]["memory"]["retained_bytes"]
        == cases["rebound"][-1]["memory"]["retained_bytes"]
    )
    assert cases["rebound"][-1]["memory"]["retention_releases"] == 1


def test_live_summary() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    for name, row in windows.items():
        assert len(row["rss"]) == len(row["retained"]) == 6
        assert row["process_delta"] == row["rss"][-1] - row["rss"][0]
        assert (
            row["choice"]
            == row["outer_choice"]
            == ("handoff" if name == "baseline" else "continuous-retention")
        )
        assert all(
            0 <= a <= b
            for a, b in zip(row["probe_start_lag_ns"], row["probe_end_lag_ns"], strict=True)
        )


def test_local_replay() -> None:
    root = Path("artifacts/common-checkout/f7f9309b25f34a7bb8f0f6d1734b2480")
    if not root.exists():
        pytest.skip("private captures unavailable")
    data = json.loads(OUTPUT.read_bytes())
    assert report(root, data["archive"]) == data
