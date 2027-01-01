import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evaluation.recall_telemetry import nanos
from scripts.database_checkout import OUTPUT, confirmed, replay
from scripts.develop_http_intervals import Window
from scripts.postgres_events import TIMEOUT, project


def test_save_errors_require_linkage_and_zero_idle() -> None:
    rows: list[dict[str, Any]] = [
        dict(
            trace_id=str(i),
            order_span=str(i),
            http=dict(gateway=502, order=503, inventory=200, payment=200),
            order_start=1,
            inventory_end=2,
            payment_start=3,
            payment_end=4,
            client_end=5,
            order_end=10,
            transport=False,
            memory={},
            redis_status=False,
            redis_error=None,
            save=dict(error=True, size=5, idle=0, start=6, end=8),
        )
        for i in range(6)
    ]
    metrics = [dict(operation="save_order", dependency="postgres", increase=5.8, result="error")]
    logs = [
        dict(trace_id=str(i), span_id=str(i), kind="save_order", result="error", event_ns=9)
        for i in range(6)
    ]
    assert confirmed(rows, metrics, logs)
    assert not confirmed(rows, [], logs)
    assert not confirmed(rows, [*metrics, dict(metrics[0], result="ok")], logs)
    assert not confirmed(rows, metrics, logs[:-1])
    for change in (
        dict(trace_id="1"),
        dict(span_id="foreign"),
        dict(event_ns=7),
        dict(result="ok"),
        dict(kind="ready"),
    ):
        assert not confirmed(rows, metrics, [dict(logs[0], **change), *logs[1:]])
    for save_change in (dict(idle=1), dict(size=0), dict(start=4), dict(error=False)):
        modified = dict(rows[0], save=dict(rows[0]["save"], **save_change))
        assert not confirmed([modified, *rows[1:]], metrics, logs)


def test_timeout_projection() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    window = Window("order", start, start + timedelta(seconds=10))
    fields = dict(
        service_name="agentops-simulator-order",
        dependency="postgres",
        trace_id="1" * 32,
        span_id="2" * 16,
        pool_size="5",
        pool_idle="0",
    )
    entry = [str(nanos(start)), TIMEOUT]
    body = dict(
        status="success",
        data=dict(resultType="streams", result=[dict(stream=fields, values=[entry])]),
    )
    assert project(window, body)[0]["kind"] == "timeout"
    fields["pool_idle"] = "-1"
    with pytest.raises(ValueError, match="pool state"):
        project(window, body)


def test_public_database_windows() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    baseline = windows["baseline"]
    assert baseline["decision"]["disposition"] == "HUMAN_HANDOFF"
    assert baseline["failed"] == 0 and baseline["order"] == [200] * 6
    fault = windows["db-pool-exhaustion"]
    assert fault["order"] == [503] * 6 and fault["idle"] == [0] * 6
    assert fault["failed"] == fault["save_error_logs"] == fault["order_error_logs"] == 6
    assert fault["readiness_error_logs"] == 4 and fault["timeout_logs"] == 0
    assert fault["decision"]["gate"]["outcome"] == "PASS"
    assert fault["decision"]["gate"]["resolved"] == 3


def test_private_database_replay() -> None:
    root = Path("artifacts/common-checkout/010baa1ac6b24888a9ccda8e9e7cbc5c")
    if not root.exists():
        pytest.skip("private database captures unavailable")
    assert asyncio.run(replay(root)) == json.loads(OUTPUT.read_bytes())
