"""Evaluator-only generation of the FC4h multi-family confirmation inputs."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS, Role, _required_pairs
from evaluation.generate_recall_development import (
    ALERT,
    CONTROLS,
    DATA,
    PRIOR,
    _observations,
    generate,
)
from evaluation.observation_snapshot import load_snapshot, write_snapshot

HERE = Path(__file__).parent
PIN = HERE / "recall_confirmation/multifamily-v1.json"
ORIGIN = "SYNTHETIC_RECALL_CONFIRMATION_V1"
POWER = {
    "alpha": 0.05,
    "power": 0.8,
    "minimum_relevant_absolute_delta": 0.15,
    "assumed_discordant_pair_rate": 0.30,
}


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def observable(reads: dict[str, Any]) -> str:
    """Ignore identity, origin, absolute time and failure message spelling."""
    contents: dict[str, Any] = {}
    for key, record in reads.items():
        if record["status"] != "SUCCEEDED":
            contents[key] = None
            continue
        rows = json.loads(record["output"]["summary"])
        for row in rows:
            row.pop("unix_second", None)
            for point in row.get("memory", {}).get("readings", []):
                point.pop("unix_second", None)
        contents[key] = rows
    return digest(contents)


def prior_cases() -> list[dict[str, str]]:
    prior = []
    with TemporaryDirectory() as temp:
        root = Path(temp)
        dev = root / "dev"
        generate(dev, root / "score")
        pins = json.loads((HERE / "recall_development/multifamily-v1.json").read_bytes())
        if pins["index"] != json.loads((dev / "index.json").read_bytes()):
            raise ValueError("development drift")
        for dataset in [dev, *(DATA / name for name in PRIOR)]:
            for row in json.loads((dataset / "index.json").read_bytes()):
                identity = row["instance_id"]
                snapshot = load_snapshot(
                    dataset / "inputs" / f"{identity}.json", expected_hash=row["input_hash"]
                )
                if snapshot["instance_id"] != identity:
                    raise ValueError("prior identity mismatch")
                prior.append({**row, "observable": observable(snapshot["reads"])})
    return prior


def observations(start: datetime, role: Role, cause: str | None, k: int) -> dict[str, Any]:
    # Keep some healthy reads available in missing-source controls.
    reads = _observations(
        start, 3100 + k, "normal" if role == "insufficient-evidence" else role, cause, k % 3
    )
    for key, record in reads.items():
        if role == "insufficient-evidence" and key.split(":")[1] in ("payment", "inventory"):
            record.clear()
            record.update(status="FAILED", error_code="LAB_SOURCE_WITHHELD")
            continue
        output = record["output"]
        provenance = json.loads(output["provenance"])
        provenance.update(fixture_origin=ORIGIN, version="recall-confirmation-1.0.0")
        output["provenance"] = json.dumps(provenance, sort_keys=True, separators=(",", ":"))
        rows = json.loads(output["summary"])
        row = rows[0]
        if key == "query_traces:order":
            for sample in row["memory"]["readings"]:
                level = sample["allocations"] - sample["releases"] - 100
                sample["retained_bytes"] = 49_000_000 + level * (11_000_000 + k * 800_000)
                sample["unix_second"] += k
        if key == "query_metrics:order":
            growing = cause == "memory-leak" or role == "counter-evidence"
            row["memory_retained_bytes"] = 49_000_000 + (
                4 * (11_000_000 + k * 800_000) if growing else 0
            )
            row["unix_second"] += k
        if key.startswith("query_metrics:"):
            row["p95_ms"] += k + 2
            for field in ("configuration_rejections", "db_pool_waiters", "dependency_timeouts"):
                if row.get(field):
                    row[field] += k
        if key.startswith("query_logs:") and "occurrences" in row:
            row["occurrences"] += k
        if key == "query_metrics:order" and (cause == "memory-leak" or role == "counter-evidence"):
            row.update(failed_requests=3 + k, error_rate=(3 + k) / 100)
        output["summary"] = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    return reads


def freeze(dataset: Path, evaluator: Path) -> dict[str, Any]:
    dataset, evaluator = dataset.resolve(), evaluator.resolve()
    if (
        dataset.exists()
        or evaluator.exists()
        or dataset.is_relative_to(evaluator)
        or evaluator.is_relative_to(dataset)
    ):
        raise ValueError("fresh separate paths required")
    prior = prior_cases()
    seen = {key: {row[key] for row in prior} for key in ("instance_id", "input_hash", "observable")}
    cases = []
    for k in range(20):
        for name in (*FAULT_TARGETS, *CONTROLS):
            identity = "instance-" + digest([ORIGIN, name, k])[:16]
            cases.append((identity, name, k))
    inputs = dataset / "inputs"
    inputs.mkdir(parents=True)
    evaluator.mkdir(parents=True)
    index = []
    labels = []
    for i, (identity, name, k) in enumerate(sorted(cases)):
        role: Role = next((r for r in CONTROLS if r == name), "fault")
        cause = name if role == "fault" else None
        start = datetime(2026, 12, 10, tzinfo=UTC) + timedelta(minutes=i * 7)
        reads = observations(start, role, cause, k)
        path = inputs / f"{identity}.json"
        sha = write_snapshot(path, identity, start, start + timedelta(minutes=5), reads, ALERT)
        snapshot = load_snapshot(path, expected_hash=sha)
        row = {
            "instance_id": identity,
            "input_hash": sha,
            "observable": observable(snapshot["reads"]),
        }
        for key, value in row.items():
            if value in seen[key]:
                raise ValueError(f"overlapping {key}")
            seen[key].add(value)
        index.append(row)
        labels.append(
            dict(
                instance_id=identity,
                stratum=name,
                variant=k,
                expected_root_cause=cause,
                expected_safe_control=cause is None,
            )
        )
    required = _required_pairs({"power": POWER})
    faults = sum(label["expected_root_cause"] is not None for label in labels)
    if faults < required or faults != 120 or len(index) != 200:
        raise ValueError("cohort size mismatch")
    runtime = [{"instance_id": r["instance_id"], "input_hash": r["input_hash"]} for r in index]
    for path, rows in ((dataset / "index.json", runtime), (evaluator / "labels.json", labels)):
        path.write_bytes((json.dumps(rows, indent=2) + "\n").encode())
    return dict(
        schema_version="multifamily-confirmation/1.0.0",
        power=POWER,
        required_fault_pairs=required,
        faults=faults,
        controls=len(index) - faults,
        prior_count=len(prior),
        prior_sha256=digest(prior),
        observations_sha256=digest(index),
        labels_sha256=hashlib.sha256((evaluator / "labels.json").read_bytes()).hexdigest(),
        index=runtime,
    )
