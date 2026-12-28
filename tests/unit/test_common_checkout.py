import json
from pathlib import Path
from typing import Any

import pytest
from scripts.select_observations import select
from scripts.verify_common_checkout import PUBLIC, replay, signals


def test_common_plan() -> None:
    windows = json.loads(PUBLIC.read_bytes())["windows"]
    assert set(windows) == {"baseline", "inventory", "order"}
    assert all(r["checkouts"] == 6 and len(r["hashes"]) == 6 for r in windows.values())
    assert windows["baseline"]["choice"] == "handoff"
    redis = windows["inventory"]
    assert redis["choice"] == "redis-timeout"
    assert redis["linked"] == redis["timeouts"] == redis["error_logs"] == redis["errors"] == 6
    assert redis["reservation_error_metric"]
    memory = windows["order"]
    assert memory["choice"] == "continuous-retention" and memory["continuous"]
    assert memory["memory_points"] == 6 and memory["rss_change"] >= memory["retained_growth"] > 0


def test_private_capture() -> None:
    root = Path("artifacts/common-checkout/29a25323a3c44d9b8da19e4eb81f317a")
    if not root.exists():
        pytest.skip("private capture unavailable")
    assert replay(root) == json.loads(PUBLIC.read_bytes())


def test_missing_or_competing_evidence() -> None:
    rows: list[dict[str, Any]] = [
        dict(
            order_end=i,
            redis_status=True,
            redis_error="timeout",
            http={"inventory": 503},
            memory={},
        )
        for i in range(1, 7)
    ]
    assert select(signals(rows, 0, 6, 6, True, "trace")) == "redis-timeout"
    for linked, logs, metric in [(5, 6, True), (6, 5, True), (6, 6, False)]:
        assert select(signals(rows, 0, linked, logs, metric, "trace")) == "handoff"
    rows[0]["http"] = {"inventory": 409}
    assert select(signals(rows, 0, 6, 6, True, "trace")) == "handoff"


def test_partial_and_discontinuous_history() -> None:
    rows: list[dict[str, Any]] = [
        dict(
            order_end=i,
            redis_status=False,
            redis_error=None,
            http={"inventory": 200},
            memory=dict(
                retained_bytes=i * 100,
                retention_allocations=i,
                retention_releases=0,
                retention_limit_bytes=1000,
            ),
        )
        for i in range(1, 7)
    ]
    for i, phase in ((2, "BEFORE"), (3, "AFTER")):
        rows[i]["memory"].update({"gc.cycle": 1, "gc.phase": phase})
    assert select(signals(rows, 500, 0, 0, False, "trace")) == "continuous-retention"
    assert select(signals(rows[:-1], 500, 0, 0, False, "trace")) == "handoff"
    rows[-1]["memory"]["retention_allocations"] = 7
    assert select(signals(rows, 500, 0, 0, False, "trace")) == "handoff"
