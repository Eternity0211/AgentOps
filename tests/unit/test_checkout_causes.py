import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from evaluation.real_scoring import CAUSES
from scripts import checkout_causes as causes
from scripts.checkout_context import build
from scripts.checkout_snapshot import CheckoutSnapshot
from scripts.verify_common_checkout import restore


def test_cause_matrix() -> None:
    summary = json.loads(causes.OUTPUT.read_bytes())
    previous = json.loads(causes.OUTPUT.with_name("checkout-compatibility.json").read_bytes())
    assert set(summary["windows"]) == set(CAUSES) | {"baseline"}
    for name, row in summary["windows"].items():
        selected = row["selection"]
        assert selected["snapshot_sha256"] == previous["windows"][name]["snapshot_sha256"]
        assert selected["key"] == (name if name in causes.SCOPES else None)
        if selected["key"] is None:
            assert selected["decision"]["disposition"] == "HUMAN_HANDOFF"
        for key in causes.SCOPES:
            entry = row[key]
            decision = entry["decision"]
            if name != key:
                assert decision["disposition"] == "HUMAN_HANDOFF"
                assert decision["gate"] is None
                continue
            assert decision == selected["decision"]
            assert decision["gate"]["outcome"] == "PASS"
            assert decision["gate"]["resolved"] == (3 if key == causes.REDIS else 5)
            assert len(entry["report_refusals"]) == 10
            assert set(entry["report_refusals"].values()) == {"outside_cause_contract"}
            assert len(entry["matched_control_pass"]) == decision["gate"]["resolved"] + 7
            assert not any(entry["matched_control_pass"].values())
    assert summary["windows"][causes.REDIS][causes.REDIS]["redis_end_after_order"] == 1


def test_absent_or_ambiguous_mechanism() -> None:
    for key in causes.SCOPES:
        assert not causes.supported([], key)
        assert not causes.supported([{}] * 11, key)
    snapshot = CheckoutSnapshot("test", (), "empty")
    with (
        patch.object(CheckoutSnapshot, "materialize", return_value=[]),
        patch.object(causes, "supported", return_value=True),
    ):
        report = causes.select(snapshot, expected="empty")
        assert report.disposition == "HUMAN_HANDOFF" and not report.candidates


@pytest.mark.skipif(
    "AGENTOPS_SIX_ARCHIVE" not in os.environ, reason="requires private development archive"
)
def test_archive() -> None:
    base = Path(os.environ["AGENTOPS_SIX_ARCHIVE"])
    assert asyncio.run(causes.replay(base)) == json.loads(causes.OUTPUT.read_bytes())
    for key in causes.SCOPES:
        store = restore(base / key, count=11)
        reads = build(store)["reads"]
        traces = reads[-1]["rows"]
        assert causes.supported(reads, key)
        if key == causes.REDIS:
            traces[0]["redis_start"] = traces[0]["redis_end"] - causes.DEADLINE_NS
            assert causes.supported(reads, key)
            traces[0]["redis_start"] += 1
        else:
            reads[7]["rows"][0]["duration_ms"] = 2000
        assert not causes.supported(reads, key)
