"""Offline seven-read routing with no scenario or expected outcome in the decision input."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence

from scripts import early_checkout
from scripts.common_checkout_gate import evaluate as downstream
from scripts.verify_common_checkout import PUBLIC, SEVEN, restore, verified_rows

OUTPUT = PUBLIC.with_name("seven-read-routing.json")
Row = dict[str, Any]


async def route(store: ExperimentEvidence) -> Row:
    rows = verified_rows(store, SEVEN)
    traces = rows[-1]
    if len(traces) != 6 or len({t["trace_id"] for t in traces}) != 6:
        raise ValueError("incomplete checkout set")
    if any("inventory" not in t["http"] for t in traces):
        decision = await early_checkout.evaluate(store, plan=SEVEN)
        return dict(
            choice="order-http-500" if decision["disposition"] == "CANDIDATES" else "handoff",
            decision=decision,
        )
    checked = await downstream(store)
    return dict(choice=checked["choice"], decision=checked["decision"])


async def replay(faults: Path, controls: Path, early: Path) -> Row:
    windows = {}
    seen = set()
    for name, root in (
        ("baseline", faults / "baseline"),
        ("redis", faults / "inventory"),
        ("memory", faults / "order"),
        ("conflict", controls / "conflict"),
        ("mixed", controls / "mixed"),
        ("repeat_baseline", early / "baseline"),
        ("early", early / "order"),
    ):
        store = restore(root, count=7)
        if store.incident in seen:
            raise ValueError("reused capture")
        seen.add(store.incident)
        decision = await route(store)
        data = verified_rows(store, SEVEN)
        traces = sorted(data[-1], key=lambda t: t["order_end"])
        windows[name] = dict(
            **decision,
            gateway=[t["http"]["gateway"] for t in traces],
            order=[t["http"]["order"] for t in traces],
            inventory=[t["http"].get("inventory") for t in traces],
            order_error_logs=len(data[5]),
            timeout_spans=sum(t.get("redis_error") == "timeout" for t in traces),
            memory_samples=sum(bool(t.get("memory")) for t in traces),
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(schema_version="seven-read-routing/1.0.0", windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for field in ("faults", "controls", "early"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    data = asyncio.run(replay(args.faults, args.controls, args.early))
    encoded = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("routing replay drift")
        print("Verified seven-read routing")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
