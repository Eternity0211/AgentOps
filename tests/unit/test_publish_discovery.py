"""Public aggregate invariants for the sealed provider development run."""

import json
from pathlib import Path

import pytest
from evaluation.recall_protocol import sha
from scripts.publish_discovery import PUBLIC, diagnostics, missing_refusals
from scripts.run_discovery import MODES, PLAN


def test_published_discovery() -> None:
    raw = PUBLIC.read_bytes()
    doc = json.loads(raw)
    assert doc["protocol"] == sha(PLAN.read_bytes())
    assert doc["billed_nanousd"] is None
    assert all(marker not in raw for marker in (b"instance-", b"request_hash", b"evidence_ids"))
    for arm in MODES:
        metrics = doc["metrics"][arm]
        calls = doc["calls"][arm]
        assert calls["requests"] == metrics["calls"]["requests"] <= 120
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
    root = tmp_path / "gateway" / "case"
    root.mkdir(parents=True)
    (root / "events.jsonl").write_text(
        json.dumps(dict(kind="local-plan", mode="survey")), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unexpected local plan"):
        diagnostics(tmp_path, [dict(mode="gateway", instance_id="case")])


def test_final_missing_only() -> None:
    candidate = dict(outcome="FAIL", reasons=["MISSING_EVIDENCE_DECLARED"])
    earlier = dict(candidates=[candidate])
    mixed = dict(candidates=[dict(candidate, reasons=[*candidate["reasons"], "OTHER"])])
    assert missing_refusals(
        [
            dict(mode="survey", rounds=[earlier, earlier]),
            dict(mode="gateway", rounds=[earlier, mixed]),
        ]
    ) == {"gateway": 0, "survey": 1}
