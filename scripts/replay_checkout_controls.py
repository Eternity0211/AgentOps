"""Evaluator-only negative controls on the same five-read acquisition plan."""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from agentops_incident_commander.domain import validate_evidence_content
from scripts.common_checkout_gate import evaluate, proposal, review
from scripts.replay_checkout_gate import PRINCIPAL, decide
from scripts.structured_hypothesis import parse
from scripts.verify_common_checkout import PUBLIC, restore, verify

OUTPUT = PUBLIC.with_name("checkout-controls.json")
Row = dict[str, Any]


async def compare(root: Path) -> Row:
    capture = verify(root)
    store = restore(root)
    at = max(e.collected_at for e in store.records.values())
    result = await evaluate(store)
    if result["choice"] != capture["choice"]:
        raise ValueError("unstable selection")
    trace = list(store.records.values())[-1]
    artifact = store.storage.retrieve(
        trace.artifact_id, incident_id=store.incident, principal=PRINCIPAL, at=at
    )
    validate_evidence_content(trace, artifact, at=at)
    rows = json.loads(json.loads(artifact.content)["summary"])
    statuses = [t["http"]["inventory"] for t in sorted(rows, key=lambda r: r["order_end"])]
    challenges = {}
    for choice in ("redis-timeout", "continuous-retention"):
        raw = proposal(store, choice)
        report = parse(raw).report()
        checked = await review(store, raw, at)
        unchecked = await decide(
            store, report.evidence_gate_claim(report.candidates[0].candidate_id), at
        )
        challenges[choice] = dict(generic_gate=unchecked, reviewed=checked)
    return dict(
        capture=capture, inventory_statuses=statuses, selection=result, challenges=challenges
    )


async def replay(base: Path) -> Row:
    windows = {name: await compare(base / name) for name in ("conflict", "mixed")}
    if windows["conflict"]["capture"]["end"] >= windows["mixed"]["capture"]["start"]:
        raise ValueError("overlapping control windows")
    return dict(schema_version="checkout-controls/1.0.0", windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().root)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("control replay drift")
        print("Verified common checkout controls")
    else:
        with OUTPUT.open("xb") as stream:
            stream.write(encoded)
