"""Replay order controls after checking the earlier nine-read development captures."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from scripts import payment_controls as previous
from scripts.verify_common_checkout import NINE, PUBLIC, inspect_capture, restore, verified_rows

OUTPUT = PUBLIC.with_name("order-controls.json")
WINDOWS = ("baseline", "memory-leak", "http-500")


async def replay(payment: Path, controls: Path, orders: Path) -> dict[str, Any]:
    raw = previous.OUTPUT.read_bytes()
    if await previous.replay(payment, controls) != json.loads(raw):
        raise ValueError("control replay drift")
    seen: set[str] = set()
    for root, names in (
        (payment, previous.PAYMENT),
        (controls, (*previous.PAYMENT, "redis-timeout")),
    ):
        for name in names:
            previous.register(restore(root / name, count=9), seen)
    windows = {}
    for name in WINDOWS:
        root = orders / name
        store = restore(root, count=9)
        previous.register(store, seen)
        data = verified_rows(store, NINE)
        routed = await previous.route(store)
        memory = {}
        if routed["branch"] == "memory":
            packet, _ = inspect_capture(store)
            memory = dict(
                continuous=packet.continuous,
                process_growth=packet.process_growth,
                retained_growth=packet.retained_growth,
                trace_points=packet.trace_points,
            )
        windows[name] = dict(
            routed,
            memory=memory,
            order_error_logs=len(data[5]),
            payment_logs=len(data[7]),
            order=[t["http"]["order"] for t in data[-1]],
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(
        schema_version="order-controls/1.0.0",
        previous_sha256=hashlib.sha256(raw).hexdigest(),
        windows=windows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("payment", "controls", "orders"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    encoded = (
        json.dumps(
            asyncio.run(replay(args.payment, args.controls, args.orders)), sort_keys=True, indent=2
        )
        + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("order control replay drift")
        print("Verified order controls")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
