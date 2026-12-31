"""Development replay of fresh payment windows and an inventory control."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence

from scripts import early_checkout, linked_payment
from scripts.common_checkout_gate import evaluate, result
from scripts.verify_common_checkout import NINE, PUBLIC, restore, verified_rows

OUTPUT = PUBLIC.with_name("payment-controls.json")
Row = dict[str, Any]
PAYMENT = ("baseline", "bad-configuration", "downstream-latency")


def path(traces: list[Row], metrics: list[Row], logs: list[Row]) -> str:
    if len(traces) != 6 or len({t["trace_id"] for t in traces}) != 6:
        return "handoff"
    if any(t.get("memory") for t in traces):
        if all(
            t.get("memory")
            and t["http"] == dict(gateway=200, order=200, inventory=200, payment=200)
            for t in traces
        ):
            return "memory"
        return "handoff"
    if not metrics and not logs and all(t["http"] == dict(gateway=502, order=500) for t in traces):
        return "early"
    if all("payment" in t["http"] for t in traces):
        return "payment"
    if (
        not metrics
        and not logs
        and all(t["http"] == dict(gateway=502, order=502, inventory=503) for t in traces)
    ):
        return "inventory"
    return "handoff"


async def route(store: ExperimentEvidence) -> Row:
    data = verified_rows(store, NINE)
    branch = path(data[-1], data[6], data[7])
    if branch == "payment":
        return dict(branch=branch, **await linked_payment.review(store))
    if branch == "early":
        return dict(branch=branch, decision=await early_checkout.evaluate(store, plan=NINE))
    if branch in ("inventory", "memory"):
        checked = await evaluate(store)
        return dict(
            branch=branch,
            observation=checked["choice"],
            decision=checked["decision"],
            controls={
                key: checked[key]["disposition"]
                for key in ("omitted_trace", "padded", "competing", "stale", "expired")
                if key in checked
            },
        )
    return dict(branch=branch, decision=result(store, "ambiguous_checkout_path"))


def register(store: ExperimentEvidence, seen: set[str]) -> None:
    traces = verified_rows(store, NINE)[-1]
    identities = {
        store.incident.value,
        store.workflow.value,
        *(r.value for r in store.records),
        *(t["trace_id"] for t in traces),
    }
    if len(traces) != 6 or len(identities) != 17 or not identities.isdisjoint(seen):
        raise ValueError("incomplete or reused payment window")
    seen.update(identities)


async def replay(previous: Path, base: Path) -> Row:
    raw = linked_payment.OUTPUT.read_bytes()
    if await linked_payment.replay(previous) != json.loads(raw):
        raise ValueError("previous payment replay drift")
    seen: set[str] = set()
    for name in PAYMENT:
        register(restore(previous / name, count=9), seen)
    windows = {}
    for name in (*PAYMENT, "redis-timeout"):
        root = base / name
        store = restore(root, count=9)
        register(store, seen)
        windows[name] = dict(
            **await route(store),
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(
        schema_version="payment-controls/1.0.0",
        previous_sha256=hashlib.sha256(raw).hexdigest(),
        windows=windows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("previous", type=Path)
    parser.add_argument("base", type=Path)
    args = parser.parse_args()
    encoded = (
        json.dumps(asyncio.run(replay(args.previous, args.base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("payment control replay drift")
        print("Verified payment controls")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
