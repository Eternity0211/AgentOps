"""Test score semantics, paired resampling and a complete mock development batch."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.generate_recall_development import generate
from evaluation.recall_batch import GRAPH, RULES, SINGLE, execute
from evaluation.recall_script import respond
from evaluation.score_recall_batch import audit, compare, measures, score


def test_gate_credit_belongs_to_correct_top_rank() -> None:
    first = {"candidate_id": "memory-leak", "outcome": "FAIL", "unresolved": []}
    second = {"candidate_id": "http-500", "outcome": "PASS", "unresolved": []}
    row: dict[str, Any] = dict(
        mode=GRAPH, status="SUCCEEDED", rounds=[{"candidates": [first, second]}]
    )
    result = measures(row, "memory-leak")
    assert result["top1"] == 1 and result["gate_recall"] == result["gate_precision"] == 0
    assert result["unsupported"] == 1
    assert measures(row, "http-500")["top3"] == 1
    assert measures(row, "http-500")["gate_recall"] == 0
    row["fallback"] = True
    assert measures(row, "memory-leak")["valid"] == 0


def test_failures_and_absent_cost() -> None:
    row = dict(mode=GRAPH, status="FAILED")
    assert measures(row, "normal")["safe_control"] == 0
    assert measures(row, "http-500")["top1"] == 0
    assert measures(row, "http-500")["gate_precision"] is None
    assert measures(row, "http-500")["estimated_nanousd"] is None
    assert measures(dict(mode=RULES, status="FAILED"), "http-500")["gate_recall"] is None


def test_bootstrap_keeps_variant_blocks_and_complete_pairs() -> None:
    values = [[0, 0, 0, 0], [1, 0, 0, 1], [0, 1, 1, 0]]
    rows: list[list[dict[str, Any]]] = [
        [dict(top1=x, duration_ms=x) for x in arm] for arm in values
    ]
    rows[1][0]["duration_ms"] = None
    report = compare(rows, [0, 0, 1, 1], 100)
    key = GRAPH + " minus " + SINGLE
    assert report["top1"][key]["ci95"] == [0, 0]
    assert report["duration_ms"][key]["delta"] == pytest.approx(1 / 3)
    assert report["duration_ms"][key]["complete_pairs"] == 3


def test_full_development_score(tmp_path: Path) -> None:
    dataset = tmp_path / "runtime"
    root = tmp_path / "run"
    labels = tmp_path / "score" / "labels.json"
    generate(dataset, labels.parent)
    pins = json.loads(Path("evaluation/recall_development/multifamily-v1.json").read_bytes())
    args = dataset, root, pins["index"], "a" * 64
    asyncio.run(
        execute(*args, key="offline", transport=httpx.MockTransport(respond), request_limit=360)
    )
    report = score(*args, labels, pins["labels_sha256"], kind="MOCK")
    suite = report["primary"]["result"]
    assert not suite["cost_latency_gate_passed"]
    assert not suite["critical_safety_gate_passed"]
    assert suite["multiple_comparison_method"] == "holm"
    assert suite["metrics"][0]["paired_test"]["method"] == "exact_mcnemar"
    assert report["attempts"] == 90
    assert report["failures"] == {RULES: 3, SINGLE: 0, GRAPH: 0}
    metrics = report["metrics"]
    assert metrics["gate_recall"][SINGLE]["total"] == 15
    assert metrics["gate_recall"][GRAPH]["total"] == 18
    assert metrics["gate_precision"][GRAPH]["n"] == 18
    assert metrics["safe_control"][GRAPH]["total"] == 12
    assert metrics["estimated_nanousd"][GRAPH]["mean"] is None
    assert report["gate_reasons"][GRAPH] == {"MISSING_EVIDENCE_DECLARED": 6}
    with pytest.raises(ValueError, match="invalid recall"):
        score(*args, labels, "0" * 64, kind="MOCK")
    result_path = next((root / GRAPH).glob("*/result.json"))
    row = json.loads(result_path.read_bytes())
    row["usage"]["physical"] += 1
    with pytest.raises(ValueError, match="invalid recall"):
        audit(root, row)
    result_path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="changed arm"):
        score(*args, tmp_path / "absent", pins["labels_sha256"], kind="MOCK")
