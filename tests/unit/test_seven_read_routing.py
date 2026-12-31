import asyncio
import json
from pathlib import Path

import pytest
from scripts.seven_read_routing import OUTPUT, replay
from scripts.verify_common_checkout import order_consistent


def test_require_one_order_log_per_failure() -> None:
    metrics = [dict(route="/v1/orders", status="502", evaluated_ns=30)]
    traces = [
        dict(
            trace_id=str(i),
            order_span=str(i),
            order_start=10,
            order_end=20,
            http=dict(gateway=502, order=502, inventory=503),
        )
        for i in range(6)
    ]
    logs = [
        dict(trace_id=str(i), span_id=str(i), event_ns=15, route="/v1/orders", status="502")
        for i in range(6)
    ]
    assert order_consistent(metrics, logs, traces, 0, 25, 30)
    for change in (
        dict(trace_id="1"),
        dict(span_id="other"),
        dict(event_ns=21),
        dict(status="500"),
        dict(route="/other"),
    ):
        assert not order_consistent(
            metrics, [dict(logs[0], **change), *logs[1:]], traces, 0, 25, 30
        )
    assert not order_consistent(metrics, logs[:-1], traces, 0, 25, 30)
    assert not order_consistent(metrics * 2, logs, traces, 0, 25, 30)


def test_seven_windows() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    candidates = dict(redis="redis-timeout", memory="continuous-retention", early="order-http-500")
    assert set(windows) == set(candidates) | {"baseline", "repeat_baseline", "conflict", "mixed"}
    for name, row in windows.items():
        assert row["choice"] == candidates.get(name, "handoff")
        assert row["decision"]["disposition"] == (
            "CANDIDATES" if name in candidates else "HUMAN_HANDOFF"
        )
        assert len(row["gateway"]) == 6
        assert row["order_error_logs"] == sum(s >= 500 for s in row["order"])
    assert windows["conflict"]["inventory"] == [409] * 6
    assert sorted(windows["mixed"]["inventory"]) == [200] * 3 + [409] * 3
    assert windows["early"]["order"] == [500] * 6
    assert windows["redis"]["timeout_spans"] == 6
    assert windows["memory"]["memory_samples"] == 6


def test_local_seven_read_replay() -> None:
    faults = Path("artifacts/common-checkout/cd440602d4714e958d618024ff74b4c8")
    controls = Path("artifacts/checkout-controls/69a5654eb8fa4788b6267d0b44e2ab75")
    early = Path("artifacts/common-checkout/517660a0bf734894a2c37fa7b8bfc078")
    if not all(p.exists() for p in (faults, controls, early)):
        pytest.skip("private captures unavailable")
    assert asyncio.run(replay(faults, controls, early)) == json.loads(OUTPUT.read_bytes())
