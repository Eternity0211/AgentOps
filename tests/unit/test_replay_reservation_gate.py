import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation.live_evidence import ExperimentEvidence
from scripts.replay_checkout_gate import decide
from scripts.replay_reservation_gate import (
    PUBLIC,
    ROOT,
    SOURCES,
    interval,
    replay,
    restore,
    timeout_claim,
)


def test_published_reservation_controls() -> None:
    windows = json.loads(PUBLIC.read_bytes())["windows"]
    assert set(windows) == {"timeout", "mixed", "conflict"}
    for name, window in windows.items():
        assert (window["timeouts"], window["conflicts"]) == {
            "timeout": (2, 0),
            "mixed": (2, 2),
            "conflict": (0, 2),
        }[name]
        results = window["decisions"]
        for key, d in results.items():
            passed = key == "undeclared_gap_control" or (key == "at_capture" and name == "timeout")
            assert d["outcome"] == ("PASS" if passed else "FAIL")
            assert d["resolved"] == (2 if key in ("missing_trace", "undeclared_gap_control") else 3)
        assert results["missing_trace"]["reasons"] == ["MISSING_EVIDENCE_DECLARED"]
        assert results["undeclared_gap_control"]["reasons"] == []
        if name != "timeout":
            assert results["at_capture"]["reasons"] == ["UNRESOLVED_COUNTER_EVIDENCE"]
        assert "EVIDENCE_STALE" in results["stale"]["reasons"]
        assert "EVIDENCE_EXPIRED" not in results["stale"]["reasons"]
        assert "EVIDENCE_EXPIRED" in results["expired"]["reasons"]


@pytest.mark.anyio
async def test_private_reservation_archive() -> None:
    published = json.loads(PUBLIC.read_bytes())
    for path in (ROOT / "artifacts/reservation-gate").glob("*/summary.json"):
        if json.loads(path.read_bytes()) == published:
            assert await replay(path.parent, published) == published
            with pytest.raises(ValueError, match="archive drift"):
                restore(
                    path.parent / "timeout",
                    interval("timeout"),
                    published["windows"]["mixed"]["sha256"],
                )
            with pytest.raises(ValueError, match="unbound interval"):
                restore(
                    path.parent / "timeout",
                    interval("mixed"),
                    published["windows"]["timeout"]["sha256"],
                )
            return
    pytest.skip("sealed local reservation archive unavailable")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "rows",
    [None, ["reservation_conflict"], ["redis_timeout", "reservation_conflict"], ["redis_timeout"]],
)
async def test_claim_uses_sealed_trace(tmp_path: Path, rows: list[str] | None) -> None:
    at = datetime(2026, 12, 1, tzinfo=UTC)
    observations = [
        dict(
            id="e-" + s,
            source=s,
            summary=json.dumps(rows) if s == "traces" else "reservation error",
        )
        for s in SOURCES
        if rows or s != "traces"
    ]
    store = ExperimentEvidence(
        tmp_path,
        "reservation-test",
        observations,
        observed_from=at - timedelta(seconds=30),
        observed_to=at,
        at=at,
        provenance_by_id={
            o["id"]: dict(tool="query_" + o["source"], records_seen=1) for o in observations
        },
    )
    store.observations[-1]["summary"] = '["redis_timeout"]'
    result = await decide(store, timeout_claim(store, at), at)
    assert result["outcome"] == ("PASS" if rows == ["redis_timeout"] else "FAIL")
    if rows is None:
        assert result["reasons"] == ["MISSING_EVIDENCE_DECLARED"]
    elif "reservation_conflict" in rows:
        assert result["reasons"] == ["UNRESOLVED_COUNTER_EVIDENCE"]
