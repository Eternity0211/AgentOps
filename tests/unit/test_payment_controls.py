import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from scripts import linked_payment
from scripts.payment_controls import OUTPUT, path, register, replay
from scripts.verify_common_checkout import restore


def test_reject_mixed_or_contradictory_inventory_paths() -> None:
    traces = [
        dict(trace_id=str(i), http=dict(gateway=502, order=502, inventory=503)) for i in range(6)
    ]
    assert path(traces, [], []) == "inventory"
    assert path(traces, [{"status": "200"}], []) == "handoff"
    assert path(traces, [], [{"status": "503"}]) == "handoff"
    assert path(traces[:-1], [], []) == "handoff"
    assert path([*traces[:-1], traces[0]], [], []) == "handoff"
    traces[0]["http"] = dict(gateway=502, order=502, inventory=200, payment=503)
    assert path(traces, [], []) == "handoff"


def test_payment_controls() -> None:
    report = json.loads(OUTPUT.read_bytes())
    assert (
        report["previous_sha256"] == hashlib.sha256(linked_payment.OUTPUT.read_bytes()).hexdigest()
    )
    windows = report["windows"]
    expected = {
        "baseline": "all_http_200",
        "bad-configuration": linked_payment.FAIL,
        "downstream-latency": linked_payment.LATE,
        "redis-timeout": "redis-timeout",
    }
    assert set(windows) == set(expected)
    for name, label in expected.items():
        row = windows[name]
        assert row["observation"] == label
        assert row["branch"] == ("inventory" if name == "redis-timeout" else "payment")
        if row["branch"] == "payment":
            assert row["matched"] and row["payment_logs"] == 6
        decision = row["decision"]
        if name == "baseline":
            assert decision["disposition"] == "HUMAN_HANDOFF"
        else:
            assert decision["disposition"] == "CANDIDATES"
            assert decision["gate"]["resolved"] == 3 and decision["gate"]["outcome"] == "PASS"
    assert windows["redis-timeout"]["controls"] == dict.fromkeys(
        ("competing", "expired", "omitted_trace", "padded", "stale"), "HUMAN_HANDOFF"
    )


def test_replay_disjoint_controls() -> None:
    previous = Path("artifacts/common-checkout/179ab26c136f45908403123861c88699")
    base = Path("artifacts/common-checkout/33580e57008a4cacafe9c05bce0fd747")
    if not previous.exists() or not base.exists():
        pytest.skip("private captures unavailable")
    assert asyncio.run(replay(previous, base)) == json.loads(OUTPUT.read_bytes())
    seen: set[str] = set()
    store = restore(base / "baseline", count=9)
    register(store, seen)
    with pytest.raises(ValueError, match="reused"):
        register(store, seen)
