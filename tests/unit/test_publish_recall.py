"""No private pair IDs, raw failure details or invented charges in aggregate reports."""

import hashlib
import json
from pathlib import Path

import pytest
from scripts.publish_recall import inventory


def test_known_usage_and_missing_charge(tmp_path: Path) -> None:
    root = tmp_path / "single-agent" / "private-id"
    root.mkdir(parents=True)
    events = [
        dict(status="STARTED", purpose="PLAN", repair_attempt=0),
        dict(
            status="FAILED",
            usage={"prompt_tokens": 20, "completion_tokens": 2},
            error_code="private-value",
        ),
        dict(status="STARTED", purpose="PLAN", repair_attempt=1),
        dict(status="FAILED", usage=None, error_code="TIMEOUT"),
    ]
    (root / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    result = inventory(
        tmp_path, "single-agent", [dict(mode="single-agent", instance_id="private-id")]
    )
    assert result["known_rate_card_nanousd"] == 8400
    assert result["billed_nanousd"] is None
    assert result["with_usage"] == 1 and result["requests"] == 2 and result["repair_requests"] == 1
    assert result["failed_calls"] == {"OTHER": 1, "TIMEOUT": 1}
    assert "private" not in json.dumps(result)


def test_refuse_unexpected_purpose(tmp_path: Path) -> None:
    root = tmp_path / "controlled-graph" / "id"
    root.mkdir(parents=True)
    (root / "events.jsonl").write_text(json.dumps(dict(status="STARTED", purpose="REMEDIATE")))
    with pytest.raises(ValueError, match="purpose"):
        inventory(tmp_path, "controlled-graph", [dict(mode="controlled-graph", instance_id="id")])


def test_published_aggregate() -> None:
    folder = Path("evaluation/recall_confirmation")
    raw = (folder / "aggregate-v2.json").read_bytes()
    assert (
        hashlib.sha256(raw).hexdigest()
        == "00fb3c81e03c30216ec292efa1b7934f419533431f8eb4d9c39dcaa0c566e555"
    )
    data = json.loads(raw)
    assert (
        data["protocol_hash"]
        == hashlib.sha256((folder / "protocol-v2.json").read_bytes()).hexdigest()
    )
    assert data["attempts"] == 600 and data["transport"] == "EXTERNAL"
    assert not any(
        word in raw
        for word in (b"instance-", b"pair_id", b"request_hash", b"candidate_id", b"messages")
    )
    calls = data["calls"]
    assert sum(c["requests"] for c in calls.values()) == 938
    for arm, c in calls.items():
        assert c["requests"] == c["with_usage"] == data["metrics"]["physical"][arm]["total"]
        assert (
            c["known_rate_card_nanousd"]
            == 300 * c["known_input_tokens"] + 1200 * c["known_output_tokens"]
        )
        assert c["billed_nanousd"] is None and not c["unresolved"]
    primary = data["primary"]
    assert not primary["critical_safety_gate_passed"] and primary["cost_latency_gate_passed"]
    top = next(m for m in primary["metrics"] if m["metric_id"] == "top1")
    assert top["claim"] == "NO_PROVEN_IMPROVEMENT" and top["pair_count"] == 120
    assert top["paired_test"]["candidate_better"] - top["paired_test"]["baseline_better"] == 15
    assert top["paired_test"]["holm_adjusted_p_value"] > 0.05
