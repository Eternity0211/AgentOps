"""Recheck the sealed development score and export aggregate diagnostics only."""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from evaluation.recall_protocol import encode, sha

from scripts.publish_recall import inventory
from scripts.run_discovery import BASE, MODES, PLAN, batch, summarize, verify

PUBLIC = PLAN.with_name("discovery-result.json")


def diagnostics(root: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    calls = {arm: inventory(root, arm, rows) for arm in MODES}
    for row in rows:
        mode = row["mode"]
        log = root / mode / row["instance_id"] / "events.jsonl"
        events = (
            [json.loads(line) for line in log.read_bytes().splitlines()] if log.exists() else []
        )
        starts = [e for e in events if e.get("status") == "STARTED"]
        plans = [e for e in events if e.get("kind") == "local-plan"]
        if mode not in MODES or any(e["mode"] != mode for e in plans):
            raise ValueError("unexpected local plan")
        if len(starts) > 4 or any(e["purpose"] != "DIAGNOSE" for e in starts):
            raise ValueError("unexpected provider calls")
        if (
            row.get("status") == "SUCCEEDED"
            and sum(e["reads"] for e in plans) != row["usage"]["reads"]
        ):
            raise ValueError("local read count mismatch")
    if any(c["requests"] > 120 for c in calls.values()):
        raise ValueError("request limit exceeded")
    return dict(calls=calls)


def missing_refusals(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(MODES, 0)
    for row in rows:
        if row.get("rounds"):
            for candidate in row["rounds"][-1]["candidates"]:
                if candidate["outcome"] == "FAIL" and candidate["reasons"] == [
                    "MISSING_EVIDENCE_DECLARED"
                ]:
                    counts[row["mode"]] += 1
    return counts


async def publication(*, check: bool = False) -> dict[str, Any]:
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
    if check:
        print("Final missing-only refusals", missing_refusals(rows))
    return dict(
        schema_version="discovery-aggregate/1.0.0",
        score_sha256=sha(raw),
        **diagnostics(root, rows),
        **result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    output = encode(asyncio.run(publication(check=check)))
    if check:
        if output != PUBLIC.read_bytes():
            raise ValueError("published score drift")
        print("Verified aggregate")
    else:
        with PUBLIC.open("xb") as stream:
            stream.write(output)
