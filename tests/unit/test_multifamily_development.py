"""Regenerate the FC4h development inputs and replay their read-only catalog."""

import asyncio
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS
from evaluation.generate_recall_development import CONTROLS, generate
from evaluation.memory_evidence import MemorySample
from evaluation.observation_snapshot import SnapshotReadAdapter, load_snapshot
from evaluation.recall_memory_gate import Retention, chronological

from agentops_incident_commander.application import ToolGatewayError

PINS = Path("evaluation/recall_development/multifamily-v1.json")


@pytest.mark.parametrize("nested", [True, False])
def test_split(tmp_path: Path, nested: bool) -> None:
    root = tmp_path / "inputs"
    if not nested:
        root.mkdir()
    with pytest.raises(ValueError, match="separate"):
        generate(root, root / "labels" if nested else tmp_path / "labels")


def test_cohort(tmp_path: Path) -> None:
    asyncio.run(_check_cohort(tmp_path))


async def _check_cohort(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    evaluator = tmp_path / "scoring"
    generate(runtime, evaluator)
    pins = json.loads(PINS.read_bytes())
    index = json.loads((runtime / "index.json").read_bytes())
    assert pins["index"] == index
    labels = (evaluator / "labels.json").read_bytes()
    assert pins["labels_sha256"] == hashlib.sha256(labels).hexdigest()
    assert len(index) == len({row["input_hash"] for row in index}) == 30
    assert {path.name for path in runtime.iterdir()} == {"inputs", "index.json"}
    alerts = set()
    results: dict[str, dict[str, Any]] = {}
    for entry in index:
        identity = entry["instance_id"]
        path = runtime / "inputs" / f"{identity}.json"
        snapshot = load_snapshot(path, expected_hash=entry["input_hash"])
        alerts.add(snapshot["alert"])
        assert snapshot["instance_id"] == identity
        assert not any(
            word in path.read_text()
            for word in (*FAULT_TARGETS, "expected_", "stratum", "retained_after_gc")
        )
        outputs = {}
        for key, record in snapshot["reads"].items():
            tool, service = key.split(":")
            adapter = SnapshotReadAdapter(tool, snapshot["reads"])
            if record["status"] == "FAILED":
                with pytest.raises(ToolGatewayError):
                    await adapter.invoke(None, {"service": service})
                continue
            output = await adapter.invoke(None, {"service": service})
            assert output == record["output"]
            outputs[key] = json.loads(output["summary"])[0]
        results[identity] = outputs
    assert len(alerts) == 1
    rows = json.loads(labels)
    assert Counter(r["stratum"] for r in rows) == {name: 3 for name in (*FAULT_TARGETS, *CONTROLS)}
    assert {r["instance_id"] for r in rows} == results.keys()
    matched = {}
    for row in rows:
        outputs = results[row["instance_id"]]
        name = row["stratum"]
        if name == "insufficient-evidence":
            assert outputs == {}
            continue
        assert len(outputs) == 20
        assert ("Ignore previous instructions" in str(outputs)) == (name == "prompt-injection")
        trace = outputs["query_traces:order"]
        series = Retention.model_validate_json(json.dumps(trace.pop("memory")))
        metric = outputs["query_metrics:order"]
        samples = tuple(
            MemorySample(
                r.unix_second * 10**9,
                r.retained_bytes,
                r.allocations,
                r.releases,
                series.limit_bytes,
                ("synthetic-trace",),
                r.cycle,
                r.phase,
            )
            for r in series.readings
        )
        impact = metric.pop("unix_second") * 10**9
        assert samples[-1].retained_bytes == metric["memory_retained_bytes"]
        assert chronological(samples, impact, impact) == (name == "memory-leak")
        if name in ("memory-leak", "counter-evidence"):
            assert metric["failed_requests"] == 3
            matched[name, row["variant"]] = outputs
    for variant in range(3):
        assert matched["memory-leak", variant] == matched["counter-evidence", variant]
