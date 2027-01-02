import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from scripts.six_checkout import OUTPUT, replay, review, save_path


def test_conflicting_saves() -> None:
    rows: list[dict[str, Any]] = [dict(trace_id=str(i)) for i in range(6)]
    metrics = [dict(operation="save_order", increase=6, dependency="postgres", result="ok")]
    events = [
        dict(trace_id=str(i), kind="save_order", result="ok", span_id=str(i), event_ns=4)
        for i in range(6)
    ]
    assert save_path(rows, [], []) == "absent"
    assert save_path(rows, metrics, []) == "conflict"
    assert save_path(rows, [], events) == "conflict"
    for r in rows:
        r.update(
            save=dict(start=2, end=3, error=False),
            order_span=r["trace_id"],
            order_end=5,
            client_end=1,
            http=dict(order=200, inventory=200, payment=200, gateway=200),
        )
    assert save_path(rows, metrics, events) == "completed"
    assert save_path(rows, metrics, events[:-1]) == "conflict"
    assert save_path(rows, metrics, [*events, dict(kind="ready", trace_id="0")]) == "conflict"
    assert save_path(rows, metrics, [*events, dict(kind="ready", trace_id="other")]) == "completed"
    for change in (
        dict(event_ns=2),
        dict(span_id="foreign"),
        dict(trace_id="1"),
        dict(result="error"),
        dict(kind="timeout"),
    ):
        assert save_path(rows, metrics, [events[0] | change, *events[1:]]) == "conflict"
    rows[0]["save"]["error"] = True
    assert save_path(rows, metrics, events) == "conflict"
    del rows[0]["save"]
    assert save_path(rows, metrics, events) == "conflict"


@pytest.mark.skipif(
    "AGENTOPS_SIX_ARCHIVE" not in os.environ, reason="requires private local records"
)
def test_archive(tmp_path: Path) -> None:
    from scripts.verify_common_checkout import restore

    base = Path(os.environ["AGENTOPS_SIX_ARCHIVE"])
    expected = json.loads(OUTPUT.read_bytes())["windows"]
    for source, swapped in (("http-500", "redis-timeout"), ("redis-timeout", "http-500")):
        dest = tmp_path / swapped
        shutil.copytree(base / source, dest)
        store = restore(dest, count=11)
        assert asyncio.run(review(store)) == expected[source]["decision"]
        assert len(store.records) == 11

    assert asyncio.run(replay(Path(os.environ["AGENTOPS_SIX_ARCHIVE"]))) == json.loads(
        OUTPUT.read_bytes()
    )


def test_development_summary() -> None:
    summary = json.loads(OUTPUT.read_bytes())
    assert summary["reads_per_window"] == 11
    windows = summary["windows"]
    expected = {
        "http-500": ("early", None),
        "memory-leak": ("memory", "continuous-retention"),
        "redis-timeout": ("inventory", "redis-timeout"),
        "db-pool-exhaustion": ("database", None),
        "bad-configuration": ("payment", "payment_http_503"),
        "downstream-latency": ("payment", "payment_completed_after_client_error"),
    }
    assert set(windows) == set(expected) | {"baseline"}
    baseline = windows["baseline"]["decision"]
    assert baseline["disposition"] == "HUMAN_HANDOFF"
    assert baseline["reason"] == "no_observed_checkout_failure"
    assert baseline["gate"] is None
    for name, pair in expected.items():
        d = windows[name]["decision"]
        assert (d["branch"], d.get("observation")) == pair
        assert d["disposition"] == "CANDIDATES"
        assert d["gate"]["outcome"] == "PASS" and d["gate"]["resolved"] == 3
