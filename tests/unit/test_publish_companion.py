"""Public aggregate invariants for the sealed provider development run."""

import json
from pathlib import Path

import pytest
from evaluation.recall_protocol import sha
from scripts.publish_companion import PUBLIC, diagnostics
from scripts.run_companion import MODES, PLAN


def test_published_companion() -> None:
    raw = PUBLIC.read_bytes()
    doc = json.loads(raw)
    assert doc["protocol"] == sha(PLAN.read_bytes())
    assert 0 <= doc["matching_plans"] <= doc["paired_plans"] <= 30
    assert 0 <= doc["augmented_attempts"] <= 30
    assert doc["billed_nanousd"] is None
    assert all(marker not in raw for marker in (b"instance-", b"request_hash", b"evidence_ids"))
    for arm in MODES:
        metrics = doc["metrics"][arm]
        calls = doc["calls"][arm]
        assert calls["requests"] == metrics["calls"]["requests"] <= 180
        assert calls["with_usage"] <= calls["requests"]
        assert calls["billed_nanousd"] is None
        assert (
            calls["known_rate_card_nanousd"]
            == 300 * calls["known_input_tokens"] + 1200 * calls["known_output_tokens"]
        )
        assert calls["reads"] <= 360
        assert metrics["valid"]["n"] == 30
        assert (
            metrics["valid"]["total"]
            + sum(metrics["calls"]["failures"].values())
            + metrics["calls"]["fallback"]
            == 30
        )
    for field, pair in doc["paired"].items():
        left, right = (doc["metrics"][m][field] for m in MODES)
        assert sum(pair.values()) == left["n"] == right["n"]
        assert right["total"] - left["total"] == pair["wins"] - pair["losses"]


def test_reject_wrong_arm(tmp_path: Path) -> None:
    root = tmp_path / "baseline" / "case"
    root.mkdir(parents=True)
    (root / "events.jsonl").write_text(
        json.dumps(dict(kind="companion-reads", decision="ADDED")), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unexpected companion"):
        diagnostics(tmp_path, [dict(mode="baseline", instance_id="case")])
