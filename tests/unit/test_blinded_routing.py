import hashlib
import json
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from scripts import replay_blinded_routing as routing
from scripts import replay_reservation_gate as archive
from scripts.select_observations import Signals, select

MEMORY = Path("artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0")
RESERVATIONS = Path("artifacts/reservation-gate/51c0ec0514b347bfaeb05b07f2838bde")


def test_numeric_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROUND_TRUTH_CANARY", "never-forward")
    spy = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="handoff"))
    monkeypatch.setattr(subprocess, "run", spy)
    assert routing.isolated(Signals()) == "handoff"
    args = spy.call_args
    assert args.args[0][1:3] == ["-I", "-S"]
    assert set(args.kwargs["env"]) <= {"SystemRoot", "WINDIR"}
    packet = json.loads(args.kwargs["input"])
    assert set(packet) == {
        "timeout_count",
        "conflict_count",
        "trace_points",
        "retained_growth",
        "process_growth",
        "continuous",
    }
    assert all(type(v) in (int, bool) for v in packet.values())
    assert "never-forward" not in str(args)
    with pytest.raises(ValueError):
        Signals(timeout_count=7)


def test_conflicting_or_incomplete_inputs() -> None:
    good = Signals(trace_points=5, retained_growth=100, process_growth=110, continuous=True)
    assert select(good) == "continuous-retention"
    assert select(Signals(timeout_count=1)) == "redis-timeout"
    for value in (
        Signals(),
        Signals(timeout_count=1, conflict_count=1),
        replace(good, timeout_count=1),
        replace(good, conflict_count=1),
        replace(good, trace_points=4),
        replace(good, continuous=False),
        replace(good, process_growth=99),
    ):
        assert select(value) == "handoff"


def test_published_routes() -> None:
    data = json.loads(routing.OUTPUT.read_bytes())
    assert (
        data["selector_sha256"]
        == hashlib.sha256(routing.SELECTOR.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    )
    assert len(data["memory"]) == 4
    assert set(data["reservations"]) == {"timeout", "conflict", "mixed"}
    for index, group in enumerate([data["reservations"], *data["memory"]]):
        if index:
            assert set(group) == {"control", "fault"}
        for arm, row in group.items():
            wanted = (
                "redis-timeout"
                if arm == "timeout"
                else "continuous-retention"
                if arm == "fault" and index > 1
                else "handoff"
            )
            assert row["choice"] == wanted
            if wanted == "handoff":
                assert row["disposition"] == "HUMAN_HANDOFF" and row["gate"] is None
            else:
                assert row["disposition"] == "CANDIDATES"
                assert row["gate"]["outcome"] == "PASS" and row["gate"]["resolved"] == 3


@pytest.mark.anyio
async def test_sealed_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    if not MEMORY.exists() or not RESERVATIONS.exists():
        pytest.skip("private development archives unavailable")
    assert await routing.replay(MEMORY, RESERVATIONS) == json.loads(routing.OUTPUT.read_bytes())
    pins = json.loads(archive.PUBLIC.read_bytes())["windows"]["timeout"]["sha256"]
    store, at, _ = archive.restore(RESERVATIONS / "timeout", archive.interval("timeout"), pins)
    for when in (at + timedelta(hours=1), at - timedelta(hours=1)):
        assert (await routing.route(store, when))["disposition"] == "HUMAN_HANDOFF"
    store.observations.clear()
    assert (await routing.route(store, at))["choice"] == "redis-timeout"
    for mock in (
        Mock(return_value="continuous-retention"),
        Mock(return_value="unknown"),
        Mock(side_effect=subprocess.TimeoutExpired("selector", 10)),
    ):
        monkeypatch.setattr(routing, "isolated", mock)
        row = await routing.route(store, at)
        assert row["disposition"] == "HUMAN_HANDOFF" and row["gate"] is None and row["refusals"]
    monkeypatch.undo()
    store.records.popitem()
    assert (await routing.route(store, at))["disposition"] == "HUMAN_HANDOFF"
