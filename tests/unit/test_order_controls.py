import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from scripts.order_controls import OUTPUT, replay
from scripts.payment_controls import path
from scripts.payment_links import ROUTE, clean_memory_path


def test_order_negative_controls() -> None:
    traces: list[dict[str, Any]] = [
        dict(trace_id=str(i), http=dict(gateway=502, order=500)) for i in range(6)
    ]
    assert path(traces, [], []) == "early"
    assert path(traces, [{"status": "200"}], []) == "handoff"
    assert path(traces, [], [{"status": "503"}]) == "handoff"
    traces[0]["memory"] = {"retained_bytes": 1}
    assert path(traces, [], []) == "handoff"


def test_memory_requires_clean_payment_path() -> None:
    rows: list[dict[str, Any]] = [
        dict(
            trace_id=str(i),
            payment_span=str(i),
            order_start=1,
            inventory_end=2,
            payment_start=3,
            payment_end=8,
            client_end=9,
            order_end=10,
            transport=False,
            memory={"retained_bytes": i},
            http=dict(gateway=200, order=200, inventory=200, payment=200),
        )
        for i in range(6)
    ]
    logs = [
        dict(
            trace_id=str(i),
            span_id=str(i),
            event_ns=7,
            route=ROUTE,
            status="200",
            duration_ms=0.000004,
        )
        for i in range(6)
    ]
    metrics = [dict(route=ROUTE, status="200", evaluated_ns=20)]
    assert path(rows, metrics, logs) == "memory"
    assert clean_memory_path(rows, metrics, logs, 20)
    assert not clean_memory_path(rows, metrics, logs[:-1], 20)
    change: dict[str, Any]
    for change in (
        dict(memory={}),
        dict(transport=True),
        dict(payment_end=10),
        dict(http=dict(gateway=502, order=502, inventory=200, payment=503)),
    ):
        assert not clean_memory_path([dict(rows[0], **change), *rows[1:]], metrics, logs, 20)
    rows[0]["memory"] = {}
    assert path(rows, metrics, logs) == "handoff"


def test_order_windows_retain_memory_miss() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    assert windows["baseline"]["decision"]["disposition"] == "HUMAN_HANDOFF"
    early = windows["http-500"]
    assert (
        early["order"] == [500] * 6 and early["order_error_logs"] == 6 and not early["payment_logs"]
    )
    assert (
        early["decision"]["gate"]["outcome"] == "PASS"
        and early["decision"]["gate"]["resolved"] == 3
    )
    leak = windows["memory-leak"]
    assert leak["branch"] == "memory" and leak["payment_logs"] == 6
    assert leak["decision"]["disposition"] == "HUMAN_HANDOFF"
    memory = leak["memory"]
    assert memory["continuous"] and memory["trace_points"] == 6
    assert 0 < memory["process_growth"] < memory["retained_growth"]


def test_order_replay() -> None:
    paths = (
        Path("artifacts/common-checkout/179ab26c136f45908403123861c88699"),
        Path("artifacts/common-checkout/33580e57008a4cacafe9c05bce0fd747"),
        Path("artifacts/common-checkout/c42d8a56641b46dcb3a34dda1549febd"),
    )
    if not all(p.exists() for p in paths):
        pytest.skip("private captures unavailable")
    assert asyncio.run(replay(*paths)) == json.loads(OUTPUT.read_bytes())
