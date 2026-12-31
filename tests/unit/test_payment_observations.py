import json
from pathlib import Path

import pytest
from scripts.payment_observations import OUTPUT, inventory_clear, observation, replay


def test_counter_without_new_errors() -> None:
    error = dict(result="error", increase=0.0)
    assert inventory_clear([error], [])
    assert not inventory_clear([dict(error, increase=0.1)], [])
    assert not inventory_clear([error], [dict(result="error")])


def test_late_requires_consistent_timing_and_no_competing_error() -> None:
    row = dict(
        order_start=1,
        redis_start=2,
        redis_end=3,
        inventory_end=4,
        payment_start=5,
        client_end=6,
        order_end=7,
        payment_end=8,
        transport=True,
        memory={},
        redis_status=False,
        redis_error=None,
        http=dict(gateway=502, order=502, inventory=200, payment=200),
    )
    assert observation(row, 0, 9) == "payment_completed_after_client_error"
    for change in (
        dict(payment_end=6),
        dict(transport=False),
        dict(payment_end=10),
        dict(redis_status=True),
        dict(memory={"retained": 1}),
        dict(http=dict(gateway=200, order=502, inventory=200, payment=200)),
    ):
        assert observation(dict(row, **change), 0, 9) == "unresolved"


def test_payment_windows() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    expected = {
        "baseline": ("all_http_200", 200, 200),
        "bad-configuration": ("payment_http_503", 502, 503),
        "downstream-latency": ("payment_completed_after_client_error", 502, 200),
    }
    assert set(windows) == set(expected)
    for name, (label, gateway, payment) in expected.items():
        row = windows[name]
        assert row["observation"] == label
        assert row["gateway"] == [gateway] * 6 and row["payment"] == [payment] * 6
        assert row["order_error_logs"] == (6 if gateway == 502 else 0)
        assert row["decision"]["disposition"] == "HUMAN_HANDOFF"
        assert row["decision"]["gate"] is None
        assert [n > 0 for n in row["server_minus_client_end_ns"]] == [
            name == "downstream-latency"
        ] * 6


def test_payment_replay() -> None:
    root = Path("artifacts/common-checkout/d6db5a34292e402785849a14ade60151")
    if not root.exists():
        pytest.skip("private payment captures unavailable")
    assert replay(root) == json.loads(OUTPUT.read_bytes())
