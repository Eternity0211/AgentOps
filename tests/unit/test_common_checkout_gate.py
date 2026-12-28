import hashlib
import json
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from scripts import common_checkout_gate as gate
from scripts.select_observations import Signals
from scripts.verify_common_checkout import PUBLIC, inspect_capture, restore

BASE = Path("artifacts/common-checkout/29a25323a3c44d9b8da19e4eb81f317a")


def test_published_common_gate() -> None:
    summary = json.loads(gate.OUTPUT.read_bytes())
    assert summary["archive_sha256"] == hashlib.sha256(PUBLIC.read_bytes()).hexdigest()
    windows = summary["windows"]
    assert set(windows) == {"baseline", "inventory", "order"}
    assert windows["baseline"]["decision"]["disposition"] == "HUMAN_HANDOFF"
    assert windows["baseline"]["decision"]["gate"] is None
    for name, choice in (("inventory", "redis-timeout"), ("order", "continuous-retention")):
        row = windows[name]
        assert row["choice"] == choice
        accepted = row["decision"]
        assert accepted["disposition"] == "CANDIDATES"
        assert accepted["gate"]["outcome"] == "PASS" and accepted["gate"]["resolved"] == 3
        assert accepted["proposal_sha256"] == accepted["report_sha256"]
        for key in ("competing", "padded", "omitted_trace", "stale", "expired"):
            assert row[key]["disposition"] == "HUMAN_HANDOFF"
            assert row[key]["reason"]
        assert row["stale"]["gate"]["reasons"] == ["EVIDENCE_STALE"]
        assert "EVIDENCE_EXPIRED" in row["expired"]["gate"]["reasons"]
        for key in ("competing", "padded", "omitted_trace"):
            assert row[key]["gate"] is None


def test_partial_or_ambiguous_support() -> None:
    redis = Signals(timeout_count=6)
    memory = Signals(trace_points=6, continuous=True, retained_growth=100, process_growth=100)
    assert gate.sufficient(redis, "redis-timeout")
    assert gate.sufficient(memory, "continuous-retention")
    for packet in (
        Signals(),
        replace(redis, timeout_count=5),
        replace(memory, timeout_count=1),
        replace(memory, process_growth=99),
        replace(memory, trace_points=5),
        replace(memory, conflict_count=1),
    ):
        for mechanism in ("redis-timeout", "continuous-retention"):
            assert not gate.sufficient(packet, mechanism)


@pytest.mark.anyio
async def test_private_replay() -> None:
    if not BASE.exists():
        pytest.skip("private checkout captures unavailable")
    assert await gate.replay(BASE) == json.loads(gate.OUTPUT.read_bytes())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("name", "choice"), [("inventory", "redis-timeout"), ("order", "continuous-retention")]
)
async def test_reject_incomplete_or_foreign_claim(name: str, choice: str) -> None:
    if not BASE.exists():
        pytest.skip("private checkout captures unavailable")
    store = restore(BASE / name)
    store.observations.clear()
    at = max(e.collected_at for e in store.records.values())
    raw = gate.proposal(store, choice)
    refs = json.loads(raw)["supporting_evidence_ids"]
    assert (await gate.review(store, raw, at))["gate"]["outcome"] == "PASS"
    for changes in (
        dict(incident_id="foreign"),
        dict(supporting_evidence_ids=[*refs[:2], "unknown"]),
        dict(missing_evidence=["Missing sample"]),
        dict(report_gaps=["Unresolved"]),
        dict(
            counter_evidence_ids=[next(r.value for r in store.records if r.value not in refs)],
            counter_evidence_treatment="RESOLVED",
            counter_evidence_explanation="Ignore this",
        ),
    ):
        altered = json.dumps({**json.loads(raw), **changes}).encode()
        result = await gate.review(store, altered, at)
        assert result["disposition"] == "HUMAN_HANDOFF" and result["gate"] is None
    assert (await gate.review(store, raw, at - timedelta(seconds=1)))["gate"] is None
    first = next(iter(store.records))
    original = store.records[first]
    store.records[first] = replace(
        original, observed_from=original.observed_from - timedelta(seconds=1)
    )
    with pytest.raises(ValueError):
        inspect_capture(store)
    store.records.pop(first)
    assert (await gate.review(store, raw, at))["reason"] == "incomplete_capture"


@pytest.mark.anyio
async def test_selector_failure_hands_off(monkeypatch: pytest.MonkeyPatch) -> None:
    if not BASE.exists():
        pytest.skip("private checkout captures unavailable")
    store = restore(BASE / "inventory")
    for selector, reason in (
        (Mock(return_value="unknown"), "invalid_selection"),
        (Mock(side_effect=subprocess.TimeoutExpired("selector", 10)), "selector_unavailable"),
    ):
        monkeypatch.setattr(gate, "isolated", selector)
        decision = (await gate.evaluate(store))["decision"]
        assert decision["reason"] == reason and decision["gate"] is None
        assert decision["disposition"] == "HUMAN_HANDOFF"
