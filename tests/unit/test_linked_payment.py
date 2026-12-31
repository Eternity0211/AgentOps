import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from scripts.linked_payment import FAIL, LATE, OUTPUT, ROUTE, linked, replay


def test_payment_corroboration() -> None:
    metrics = [dict(route=ROUTE, status="200", evaluated_ns=90)]
    rows = [
        dict(
            trace_id=str(i),
            payment_span=str(i),
            order_start=1,
            payment_start=10,
            payment_end=40,
            client_end=25,
            transport=True,
            http={"payment": 200},
        )
        for i in range(6)
    ]
    logs: list[dict[str, Any]] = [
        dict(
            trace_id=str(i),
            span_id=str(i),
            route=ROUTE,
            status="200",
            event_ns=39,
            duration_ms=0.000031,
        )
        for i in range(6)
    ]
    # A 31 ns middleware timer can enclose a 30 ns payment span.
    assert linked(rows, metrics, logs, 90)
    assert not linked(rows, metrics, logs[:-1], 90)
    assert not linked(rows, metrics, logs, 91)
    assert not linked(rows, metrics * 2, logs, 90)
    assert not linked(rows, [], logs, 90)
    for change in (
        dict(trace_id="1"),
        dict(span_id="other"),
        dict(status="503"),
        dict(route="/other"),
        dict(event_ns=25),
        dict(event_ns=41),
        dict(duration_ms=0.000014),
        dict(duration_ms=0.000039),
        dict(duration_ms=float("nan")),
    ):
        assert not linked(rows, metrics, [dict(logs[0], **change), *logs[1:]], 90)


def test_public_payment_decisions() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    assert set(windows) == {"baseline", "bad-configuration", "downstream-latency"}
    for name, label in (
        ("baseline", "all_http_200"),
        ("bad-configuration", FAIL),
        ("downstream-latency", LATE),
    ):
        row = windows[name]
        assert row["matched"] and row["observation"] == label
        assert row["payment_logs"] == len(row["duration_ms"]) == 6
        assert row["statuses"] == (["503"] if label == FAIL else ["200"])
        decision = row["decision"]
        if name == "baseline":
            assert decision["disposition"] == "HUMAN_HANDOFF" and decision["gate"] is None
        else:
            assert decision["disposition"] == "CANDIDATES"
            assert decision["gate"]["outcome"] == "PASS"
            assert decision["gate"]["resolved"] == 3


def test_local_linked_payment() -> None:
    base = Path("artifacts/common-checkout/179ab26c136f45908403123861c88699")
    if not base.exists():
        pytest.skip("private payment archive unavailable")
    assert asyncio.run(replay(base)) == json.loads(OUTPUT.read_bytes())
