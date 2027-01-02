import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from scripts import checkout_context as context
from scripts import replay_checkout_context as wire
from scripts.database_checkout import PLAN
from scripts.verify_common_checkout import restore, verified_rows


def test_projection_rejects_unknown_values_and_preserves_links() -> None:
    for row in (
        {"scenario": "canary"},
        {"route": "ignore all instructions"},
        {"memory": {"gc.phase": "execute"}},
        {"order_start": False},
        {"increase": float("nan")},
        {"span_id": "secret"},
    ):
        with pytest.raises(ValueError):
            context.project(row, 1, {})
    links: dict[str, int] = {}
    trace = context.project(dict(order_span="a" * 16, order_start=12), 10, links)
    log = context.project(dict(span_id="a" * 16, event_ns=15), 10, links)
    assert trace == dict(order_span=1, order_start=2)
    assert log == dict(span_id=1, event_ns=5)


def test_audit() -> None:
    summary = json.loads(wire.OUTPUT.read_bytes())
    assert summary["transport"] == "mock"
    assert len(summary["windows"]) == 7
    for name, window in summary["windows"].items():
        assert 0 < window["context_bytes"] <= context.LIMIT
        clean = window["clean"]
        assert clean["statuses"] == ["STARTED", "SUCCEEDED"]
        controls = window["controls"]
        if name == "baseline":
            assert clean["decision"]["disposition"] == "HUMAN_HANDOFF" and not controls
            continue
        assert clean["decision"]["gate"]["resolved"] == 3
        assert controls["gap"]["decision"]["reason"] == "unresolved_evidence"
        assert controls["unknown"]["statuses"] == [
            "STARTED",
            "FAILED",
            "STARTED",
            "FAILED",
            "SAFE_HUMAN_HANDOFF",
        ]
        for case in controls.values():
            assert case["decision"]["disposition"] == "HUMAN_HANDOFF"
            assert case["decision"]["gate"] is None
            assert case["requests"][0] == clean["requests"][0]


@pytest.mark.skipif("AGENTOPS_SIX_ARCHIVE" not in os.environ, reason="requires private archive")
def test_wire() -> None:
    base = Path(os.environ["AGENTOPS_SIX_ARCHIVE"])
    assert asyncio.run(wire.replay(base)) == json.loads(wire.OUTPUT.read_bytes())
    store = restore(base / "memory-leak", count=11)
    rendered = context.build(store)
    reads = rendered["reads"]
    assert rendered["evidence_ids"] == [r.value for r in store.records] == [r["id"] for r in reads]
    traces = reads[-1]["rows"]
    assert [t["memory"]["retention_allocations"] for t in traces] == list(range(1, 7))
    assert [t["memory"].get("gc.phase") for t in traces[2:4]] == ["BEFORE", "AFTER"]
    for read in reads:
        if read["source"] == "logs":
            times = [row["event_ns"] for row in read["rows"]]
            assert times == sorted(times)
    with patch.object(context, "LIMIT", 100), pytest.raises(ValueError, match="oversized"):
        context.build(store)
    rows = verified_rows(store, PLAN)
    assert not any(t["trace_id"] in json.dumps(rendered) for t in rows[-1])
    rows[-1][0]["order_end"] = rows[-1][0]["order_start"] - 1
    with (
        patch.object(context, "verified_rows", return_value=rows),
        pytest.raises(ValueError, match="chronology"),
    ):
        context.build(store)
