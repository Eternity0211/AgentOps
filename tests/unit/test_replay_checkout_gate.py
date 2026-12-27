import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation.live_evidence import ExperimentEvidence
from scripts.replay_checkout_gate import PLAN, PUBLIC, decide, replay, restore

from agentops_incident_commander.domain import EvidenceId, IncidentId, RootCauseEvidenceClaim


def test_published_decisions() -> None:
    doc = json.loads(PUBLIC.read_bytes())
    assert doc["archive_sha256"] == hashlib.sha256(PLAN.read_bytes()).hexdigest()
    assert set(doc["windows"]) == {"baseline", "after", "fault", "inventory"}
    for name, row in doc["windows"].items():
        assert set(row) == {"at_capture", "stale", "expired", "trace_only", "unresolved_counter"}
        for key, result in row.items():
            passed = name == "fault" and key == "at_capture"
            assert result["outcome"] == ("PASS" if passed else "FAIL")
            assert result["resolved"] == (1 if key == "trace_only" else 2)
            assert bool(result["reasons"]) != passed
        assert "EVIDENCE_STALE" in row["stale"]["reasons"]
        assert "EVIDENCE_EXPIRED" not in row["stale"]["reasons"]
        assert "EVIDENCE_EXPIRED" in row["expired"]["reasons"]
        assert row["trace_only"]["reasons"] == ["INSUFFICIENT_INDEPENDENT_SOURCES"]
        assert "UNRESOLVED_COUNTER_EVIDENCE" in row["unresolved_counter"]["reasons"]
        if name != "fault":
            assert "MISSING_EVIDENCE_DECLARED" in row["at_capture"]["reasons"]


@pytest.mark.anyio
async def test_private_replay() -> None:
    base = PLAN.parents[2] / "artifacts" / "checkout-chain"
    for path in base.glob("*/summary.json"):
        if path.read_bytes() == PLAN.read_bytes():
            assert await replay(path.parent) == json.loads(PUBLIC.read_bytes())
            return
    pytest.skip("sealed local checkout capture unavailable")


def test_reject_changed_audit(tmp_path: Path) -> None:
    (tmp_path / "audit.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="archive drift"):
        restore(tmp_path, json.loads(PLAN.read_bytes())["windows"]["fault"])


@pytest.mark.anyio
async def test_isolated_counter_and_missing_reference(tmp_path: Path) -> None:
    at = datetime(2026, 11, 3, tzinfo=UTC)
    store = ExperimentEvidence(
        tmp_path,
        "checkout-test",
        [
            dict(id="trace-a", source="traces", summary="checkout 502 with order 500"),
            dict(id="metric-b", source="metrics", summary="order HTTP 500 increase"),
            dict(id="log-c", source="logs", summary="checkout failed after inventory rejection"),
        ],
        observed_from=at - timedelta(seconds=10),
        observed_to=at,
        at=at,
    )
    trace, metric, log = tuple(store.records)
    claim = RootCauseEvidenceClaim(store.incident, "checkout-order-http-500", (trace, metric))
    assert (await decide(store, claim, at))["outcome"] == "PASS"
    counter = await decide(store, replace(claim, counter_evidence_ids=(log,)), at)
    assert counter["resolved"] == 3
    assert counter["reasons"] == ["UNRESOLVED_COUNTER_EVIDENCE"]
    missing = await decide(
        store, replace(claim, supporting_evidence_ids=(trace, EvidenceId("missing"))), at
    )
    assert missing["resolved"] == 1 and missing["outcome"] == "FAIL"
    foreign = await decide(store, replace(claim, incident_id=IncidentId("foreign")), at)
    assert foreign["resolved"] == 0 and foreign["outcome"] == "FAIL"
