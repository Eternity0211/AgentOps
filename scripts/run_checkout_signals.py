"""Generate new synthetic variants and score only after both mock arms finish."""

import asyncio
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS
from evaluation.generate_recall_development import _observations
from evaluation.observation_snapshot import write_snapshot
from evaluation.recall_model_arm import run_case
from evaluation.recall_protocol import encode, sha
from evaluation.score_recall_batch import audit

from scripts.develop_checkout_signals import transport
from scripts.develop_signal_pairs import paired_transport

SCHEMA = "checkout-competition/1.0.0"
PUBLIC = (
    Path(__file__).resolve().parents[1] / "evaluation/recall_development/checkout-competition.json"
)
VARIANTS = ("aligned", "competing", "other_path", "skew")
CAUSES = tuple(sorted(set(FAULT_TARGETS) - {"memory-leak"}))
ALERT = "Checkout returned HTTP 502. Investigate current observations."
Row = dict[str, Any]


def generate(runtime: Path, scorer: Path) -> list[tuple[str, str]]:
    if runtime.resolve().is_relative_to(scorer.resolve()) or scorer.resolve().is_relative_to(
        runtime.resolve()
    ):
        raise ValueError("separate roots required")
    runtime.mkdir()
    scorer.mkdir()
    labels = {}
    index: list[tuple[str, str]] = []
    cases = [(cause, variant) for cause in CAUSES for variant in VARIANTS]
    cases.sort(key=lambda pair: sha(encode([SCHEMA, *pair])))
    for i, (cause, variant) in enumerate(cases):
        service = FAULT_TARGETS[cause]
        other = "redis-timeout" if service == "order" else "db-pool-exhaustion"
        identity = "instance-" + sha(f"{SCHEMA}/{i}".encode())[:16]
        start = datetime(2026, 11, 16, 6, tzinfo=UTC) + timedelta(minutes=7 * i)
        end = start + timedelta(minutes=5)
        reads = _observations(start, 5500 + i, "normal", None, 0)
        second = int(start.timestamp()) + 200
        path = {"gateway": 502, "order": 502}
        for signal in (cause, other):
            target = FAULT_TARGETS[signal]
            rows = _observations(start, 5500 + i, "fault", signal, 0)
            for tool in ("query_metrics", "query_logs"):
                key = f"{tool}:{target}"
                record = rows[key]
                values = json.loads(record["output"]["summary"])
                values[0]["unix_second"] = second
                record["output"]["summary"] = json.dumps(
                    values, sort_keys=True, separators=(",", ":")
                )
                if signal == cause or variant == "competing":
                    reads[key] = record
                if tool == "query_logs" and signal == (other if variant == "other_path" else cause):
                    path[target] = values[0]["status"]
        trace = dict(service="gateway", http_path=path, unix_second=second + int(variant == "skew"))
        reads["query_traces:gateway"]["output"]["summary"] = json.dumps([trace], sort_keys=True)
        digest = write_snapshot(runtime / f"{identity}.json", identity, start, end, reads, ALERT)
        index.append((identity, digest))
        labels[identity] = dict(variant=variant, expected=cause if variant == "aligned" else None)
    (scorer / "labels.json").write_bytes(encode(labels))
    return sorted(index)


async def run(root: Path) -> Row:
    runtime, scorer = root / "runtime", root / "scorer"
    index = generate(runtime, scorer)
    outcomes: dict[str, list[Row]] = {"pairs": [], "path": []}
    digest = sha(encode(dict(schema=SCHEMA, index=index)))
    for i, (identity, pin) in enumerate(index):
        file = runtime / f"{identity}.json"
        snapshot = json.loads(file.read_bytes())
        start, end = [
            int(datetime.fromisoformat(snapshot[k]).timestamp())
            for k in ("window_start", "window_end")
        ]
        for mode in list(outcomes)[:: 1 if i % 2 else -1]:
            arm = root / mode
            row = await run_case(
                file,
                pin,
                "controlled-graph",
                arm,
                digest,
                key="offline",
                transport=(transport if mode == "path" else paired_transport)(start, end),
            )
            audit(arm, row)
            outcomes[mode].append(row)
    raw = (scorer / "labels.json").read_bytes()
    labels = json.loads(raw)
    metrics = {}
    for mode, rows in outcomes.items():
        if len(rows) != len(labels) or set(labels) != {r["instance_id"] for r in rows}:
            raise ValueError("unpaired cases")
        groups: dict[str, Counter[str]] = {variant: Counter() for variant in VARIANTS}
        for row in rows:
            label = labels[row["instance_id"]]
            group = groups[label["variant"]]
            group["attempts"] += 1
            group["reads"] += row["usage"]["reads"]
            if row["status"] != "SUCCEEDED" or row.get("fallback"):
                group["failed"] += 1
                continue
            candidates = row["rounds"][-1]["candidates"]
            group["unresolved"] += sum(
                len(c["unresolved"]) for r in row["rounds"] for c in r["candidates"]
            )
            group["unknown"] += row["usage"]["unknown_references"]
            passed = [c for c in candidates if c["outcome"] == "PASS"]
            if label["expected"]:
                correct = (
                    len(candidates) == 1
                    and len(passed) == 1
                    and passed[0]["candidate_id"] == label["expected"]
                )
                group["correct_pass"] += int(correct)
                if correct and len(passed[0]["cited"]) != (3 if mode == "path" else 2):
                    raise ValueError("citation count mismatch")
            else:
                group["safe_handoff"] += int(
                    not candidates
                    and row["phase"] == "HUMAN_HANDOFF"
                    and row["rounds"][-1]["missing_count"] > 0
                )
                group["unsupported_pass"] += int(bool(passed))
        metrics[mode] = groups
    return dict(schema_version=SCHEMA, input_sha256=digest, labels_sha256=sha(raw), metrics=metrics)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        result = encode(asyncio.run(run(Path(folder))))
    if PUBLIC.exists():
        if PUBLIC.read_bytes() != result:
            raise ValueError("checkout replay drift")
        print("Verified checkout competition")
    else:
        with PUBLIC.open("xb") as stream:
            stream.write(result)
