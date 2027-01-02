import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from scripts.six_checkout import reservations
from scripts.six_checkout_controls import OUTPUT, contradict, replay


def test_reservation_windows() -> None:
    rows: list[dict[str, Any]] = [
        dict(trace_id=str(i), redis_end=10 * i, inventory_end=10 * i + 5, http={"inventory": 200})
        for i in range(6)
    ]
    metrics = [dict(operation="reserve_inventory", dependency="redis", result="ok", increase=4.1)]
    logs = [
        dict(operation="reserve_inventory", dependency="redis", result="ok", event_ns=i * 10 + 1)
        for i in range(6)
    ]
    assert reservations(rows, metrics, logs)
    assert not reservations(rows, [], logs)
    assert not reservations(rows, metrics, logs[:-1])
    assert not reservations(rows, metrics, [*logs[:-1], logs[0]])
    assert not reservations(rows, metrics, [*logs[:-1], logs[-1] | dict(result="error")])
    assert not reservations(rows, [*metrics, metrics[0] | dict(result="error")], logs)
    rows[0]["inventory_end"] = 12
    assert not reservations(rows, metrics, logs)


def test_control_targets_orders() -> None:
    data: list[list[dict[str, Any]]] = [[] for _ in range(11)]
    data[4] = [dict(route="/readyz", status="503"), dict(route="/v1/orders", status="503")]
    changed = contradict(data, 4)
    assert changed[4][0] == data[4][0]
    assert changed[4][1]["status"] == "500"
    assert data[4][1]["status"] == "503"


def test_controls_cover_every_read() -> None:
    summary = json.loads(OUTPUT.read_bytes())
    assert len(summary["windows"]) == 7 and len(summary["plan"]) == 11
    for row in summary["windows"].values():
        assert row["missing"] == ["incomplete_read_plan"] * 11
        assert len(row["contradictory"]) == 11 and all(row["contradictory"])
        assert row["contradictory"][2:4] == ["inconsistent_reservations"] * 2


@pytest.mark.skipif(
    "AGENTOPS_SIX_ARCHIVE" not in os.environ, reason="requires local development archive"
)
def test_archive_controls() -> None:
    assert asyncio.run(replay(Path(os.environ["AGENTOPS_SIX_ARCHIVE"]))) == json.loads(
        OUTPUT.read_bytes()
    )
