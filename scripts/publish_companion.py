"""Recheck the sealed development score and export aggregate diagnostics only."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from evaluation.recall_protocol import encode, sha

from scripts.publish_recall import inventory
from scripts.run_companion import BASE, MODES, PLAN, batch, summarize, verify

PUBLIC = PLAN.with_name("companion-result.json")


def diagnostics(root: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    calls = {arm: inventory(root, arm, rows) for arm in MODES}
    if sum(c["requests"] for c in calls.values()) > 360:
        raise ValueError("request limit exceeded")
    plans: dict[str, dict[str, str]] = {m: {} for m in MODES}
    added = 0
    for row in rows:
        k, m = row["instance_id"], row["mode"]
        log = root / m / k / "events.jsonl"
        if not log.exists():
            continue
        events = [json.loads(line) for line in log.read_bytes().splitlines()]
        groups = [e for e in events if e.get("kind") == "read-group-partition"]
        if groups and "effective" in groups[0]:
            plans[m][k] = groups[0]["effective"]
        additions = [
            e for e in events if e.get("kind") == "companion-reads" and e.get("decision") == "ADDED"
        ]
        if additions:
            if (
                m != "companion"
                or len(additions) != 1
                or additions[0]["original"] != plans[m].get(k)
                or additions[0]["request_hash"] != groups[0]["request_hash"]
            ):
                raise ValueError("unexpected companion plan")
            added += 1
    left, right = (plans[m] for m in MODES)
    both = left.keys() & right.keys()
    return dict(
        calls=calls,
        paired_plans=len(both),
        matching_plans=sum(left[i] == right[i] for i in both),
        augmented_attempts=added,
    )


async def publication() -> dict[str, Any]:
    digest = verify()
    raw = (BASE / "score.json").read_bytes()
    root = BASE / "run"
    rows = await batch(
        BASE / "runtime",
        root,
        digest,
        "unused",
        httpx.HTTPTransport(retries=0, trust_env=False),
        collect=True,
    )
    result = dict(protocol=digest, **summarize(rows, root, BASE / "evaluator/labels.json"))
    if encode(result) != raw:
        raise ValueError("private score mismatch")
    return dict(
        schema_version="companion-aggregate/1.0.0",
        score_sha256=sha(raw),
        **diagnostics(root, rows),
        **result,
    )


if __name__ == "__main__":
    output = encode(asyncio.run(publication()))
    with PUBLIC.open("xb") as stream:
        stream.write(output)
