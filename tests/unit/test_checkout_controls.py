import json
from pathlib import Path

import pytest
from scripts.common_checkout import capture
from scripts.replay_checkout_controls import OUTPUT, replay


def test_control_decisions() -> None:
    windows = json.loads(OUTPUT.read_bytes())["windows"]
    assert set(windows) == {"conflict", "mixed"}
    for name, window in windows.items():
        expected = [409] * 6 if name == "conflict" else [200, 409] * 3
        assert window["inventory_statuses"] == expected
        facts = window["capture"]
        assert facts["checkouts"] == 6
        assert facts["linked"] == facts["error_logs"] == facts["errors"] == expected.count(409)
        assert facts["reservation_error_metric"] and facts["timeouts"] == 0
        assert window["selection"]["choice"] == "handoff"
        assert window["selection"]["decision"]["disposition"] == "HUMAN_HANDOFF"
        assert set(window["challenges"]) == {"redis-timeout", "continuous-retention"}
        for challenge in window["challenges"].values():
            assert challenge["generic_gate"]["resolved"] == 3
            assert challenge["generic_gate"]["outcome"] == "PASS"
            assert challenge["reviewed"]["disposition"] == "HUMAN_HANDOFF"
            assert challenge["reviewed"]["gate"] is None
            assert challenge["reviewed"]["reason"] == "insufficient_or_competing_signals"


@pytest.mark.anyio
async def test_private_controls() -> None:
    base = Path("artifacts/checkout-controls/0785d8eb91dc4bbb8721bb67ca92efb5")
    if not base.exists():
        pytest.skip("private checkout controls unavailable")
    assert await replay(base) == json.loads(OUTPUT.read_bytes())


@pytest.mark.anyio
async def test_invalid_checkout_schedule(tmp_path: Path) -> None:
    for skus in (("interval-123456789abc",) * 5, ("widget",) * 6, ()):
        with pytest.raises(ValueError, match="six local"):
            await capture(tmp_path / "capture", skus=skus)
        assert not (tmp_path / "capture").exists()
