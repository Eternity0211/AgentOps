import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from evaluation.real_scoring import CAUSES, Outcome
from evaluation.score_confirmation_v2 import _correct_top1, _unsupported_count
from evaluation.structured_model import fingerprint
from scripts.audit_checkout_comparison import ARMS, OUTPUT, audit, mechanism, verify_inputs
from scripts.checkout_snapshot import SLOTS, CheckoutSnapshot


def fixture() -> CheckoutSnapshot:
    rows = [dict(service=s, source=t, id=f"ref-{i}") for i, (s, t, _, _) in enumerate(SLOTS)]
    return CheckoutSnapshot(
        "incident",
        tuple(json.dumps(r).encode() for r in rows),
        fingerprint(["incident", SLOTS, rows]),
    )


def test_shared_input_integrity() -> None:
    snapshot = fixture()
    assert len(set(SLOTS)) == 11
    assert len({s[:2] for s in SLOTS}) == 7
    view = snapshot.read(SLOTS[0], expected=snapshot.digest)
    view["id"] = "changed"
    assert snapshot.read(SLOTS[0], expected=snapshot.digest)["id"] == "ref-0"
    assert snapshot.read(SLOTS[1], expected=snapshot.digest)["id"] == "ref-1"
    arms = dict.fromkeys(ARMS, snapshot)
    verify_inputs(arms, snapshot.digest)
    for changed in (
        replace(snapshot, incident="foreign"),
        replace(snapshot, payloads=snapshot.payloads[:-1]),
        replace(snapshot, payloads=snapshot.payloads[::-1]),
    ):
        with pytest.raises(ValueError, match="snapshot mismatch"):
            verify_inputs(arms | {ARMS[-1]: changed}, snapshot.digest)
    with pytest.raises(ValueError, match="four distinct"):
        verify_inputs(dict.fromkeys(ARMS[:-1], snapshot), snapshot.digest)
    with pytest.raises(ValueError, match="four distinct"):
        verify_inputs(
            dict.fromkeys((*ARMS[:-1], "controlled-graph-simulated-memory"), snapshot),
            snapshot.digest,
        )


def test_score_contract() -> None:
    summary = json.loads(OUTPUT.read_bytes())
    assert summary["missing_arms"] == ["controlled-graph-memory"]
    assert summary["independent_cases"] == summary["scored_attempts"] == 0
    windows = summary["windows"]
    assert windows["baseline"]["status"] == "baseline_handoff"
    assert {name for name, v in windows.items() if v["status"] == "mechanism_observed"} == {
        "redis-timeout",
        "downstream-latency",
    }
    for label in CAUSES:
        row = windows[label]
        # An isolated scorer probe, never written to any attempt ledger.
        probe = Outcome(
            instance_id="test",
            mode="controlled-graph",
            protocol_hash=summary["protocol_sha256"],
            input_hash=row["snapshot_sha256"],
            status="SUCCEEDED",
            candidates=(row["observation"],),
            gate_pass=True,
        )
        assert not _correct_top1(label, probe)
        assert _unsupported_count(label, probe) == 1
        assert _correct_top1(label, probe.model_copy(update={"candidates": (label,)}))


def test_conflicting_timing_and_status() -> None:
    traces = [
        dict(
            trace_id=i,
            transport=True,
            http=dict(payment=200, inventory=503),
            payment_start=1,
            client_end=2,
            payment_end=3,
            redis_error="timeout",
            redis_status=True,
        )
        for i in range(6)
    ]
    rows = [dict(rows=traces)]
    assert not mechanism("downstream-latency", rows)
    assert not mechanism("redis-timeout", rows)
    for t in traces:
        t.update(
            http=dict(order=502, gateway=502, inventory=200, payment=200),
            redis_status=False,
            redis_error=None,
        )
    assert mechanism("downstream-latency", rows)
    traces[1].update(client_end=3)
    assert not mechanism("downstream-latency", rows)
    for t in traces:
        t.update(
            http=dict(order=502, gateway=502, inventory=503),
            redis_status=True,
            redis_error="timeout",
        )
    assert mechanism("redis-timeout", rows)
    traces[1].update(redis_error=None)
    assert not mechanism("downstream-latency", rows)
    assert not mechanism("redis-timeout", rows)


@pytest.mark.skipif("AGENTOPS_SIX_ARCHIVE" not in os.environ, reason="requires private archive")
def test_archive() -> None:
    assert asyncio.run(audit(Path(os.environ["AGENTOPS_SIX_ARCHIVE"]))) == json.loads(
        OUTPUT.read_bytes()
    )
