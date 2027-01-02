import asyncio
import json

import pytest
from scripts.capture_pg_checkout import SAMPLED
from scripts.pool_wait_gate import OUTPUT, replay, supported


def test_wait_requires_matching_phase_and_sustained_samples() -> None:
    phase = dict(
        trace_id="trace",
        span_id="span",
        start=1,
        end=400_000_000,
        capacity=5,
        size=5,
        idle=0,
        idle_after=0,
        phase="acquire",
        outcome="timeout",
        classification="pool_wait_timeout",
        acquired=False,
        inserted=False,
    )
    points = [
        dict(trace_id="trace", span_id="span", sample_ns=t, capacity=5, size=5, idle=0)
        for t in (2, 100_000_000, 300_000_000)
    ]
    assert supported(phase, points)
    for key in phase:
        assert not supported({k: v for k, v in phase.items() if k != key}, points)
    for change in (
        dict(phase="execute"),
        dict(acquired=True),
        dict(inserted=True),
        dict(idle_after=1),
    ):
        assert not supported(phase | change, points)
    assert not supported(phase, points[:2])
    for key in points[0]:
        assert not supported(phase, [{k: v for k, v in points[0].items() if k != key}, *points[1:]])
    for change in (
        dict(trace_id="foreign"),
        dict(span_id="foreign"),
        dict(sample_ns=1),
        dict(sample_ns=100_000_000),
        dict(sample_ns=400_000_000),
        dict(sample_ns=220_000_000),
        dict(idle=False),
        dict(idle=1),
        dict(size=4),
        dict(capacity=6),
    ):
        assert not supported(phase, [*points[:2], points[2] | change])


def test_only_wait_passes() -> None:
    cases = json.loads(OUTPUT.read_bytes())["results"]
    assert set(cases) == {"occupied", "normal", "slow-query", "slow-release"}
    for name, row in cases.items():
        assert row["decision"]["resolved"] == 2
        assert row["decision"]["outcome"] == ("PASS" if name == "occupied" else "FAIL")
        assert row["handoff_required"] is (name != "occupied")
        if name != "normal":
            assert row["idle"] == [0, 0, 0]
    controls = cases["occupied"]["controls"]
    assert controls["stale"]["reasons"] == ["EVIDENCE_STALE"]
    assert "EVIDENCE_EXPIRED" in controls["expired"]["reasons"]
    assert "UNRESOLVED_COUNTER_EVIDENCE" in controls["unresolved_counter"]["reasons"]
    for key in ("metrics_only", "trace_only"):
        assert controls[key]["reasons"] == ["INSUFFICIENT_INDEPENDENT_SOURCES"]
    assert all(c["outcome"] == "FAIL" for c in controls.values())


@pytest.mark.skipif(not SAMPLED.exists(), reason="private checkout capture unavailable")
def test_replay() -> None:
    assert asyncio.run(replay()) == json.loads(OUTPUT.read_bytes())
