"""Offline reconstruction of discovery requests and final candidate gap coverage."""

import asyncio
import json
from collections import Counter
from typing import Any

from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS
from evaluation.recall_protocol import encode

from scripts.companion_context import replay
from scripts.companion_gaps import observations
from scripts.develop_gap_topics import TOPICS
from scripts.publish_discovery import PUBLIC, publication
from scripts.run_discovery import BASE, MODES

OUT = PUBLIC.with_name("discovery-context.json")
SOURCES = {"METRICS": "metrics", "LOGS": "logs", "TRACES": "traces"}


def classify(claim: dict[str, Any], rows: list[dict[str, str]]) -> Counter[str]:
    """Count service/source overlaps only. A topic never proves a gap is resolved."""
    topics = claim["missing_topics"]
    if sum(topics.values()) != claim["missing_count"]:
        raise ValueError("topic count mismatch")
    target = FAULT_TARGETS[claim["candidate_id"]]
    support = set(claim["supporting"])
    counter = set(claim["counter"])
    if support & counter:
        raise ValueError("conflicting citation")
    available: dict[str, set[str]] = {}
    for row in rows:
        values = json.loads(row["summary"])
        if (
            isinstance(values, list)
            and len(values) == 1
            and isinstance(values[0], dict)
            and values[0].get("service") == target
        ):
            available.setdefault(row["source"], set()).add(row["id"])
    counts: Counter[str] = Counter()
    for topic, n in topics.items():
        if topic not in {*TOPICS, "UNKNOWN", "MIXED"} or type(n) is not int or n <= 0:
            raise ValueError("invalid topic")
        state = "unmapped"
        if topic in SOURCES:
            ids = available.get(SOURCES[topic], set())
            if ids & support:
                state = "support"
            elif ids & counter:
                state = "counter"
            elif ids:
                state = "uncited"
            else:
                state = "absent"
        counts[f"{topic}.{state}"] += n
    return counts


async def analyze() -> dict[str, Any]:
    published = await publication()
    if encode(published) != PUBLIC.read_bytes():
        raise ValueError("public score mismatch")
    arms = {}
    for mode in MODES:
        counts: Counter[str] = Counter()
        gaps: Counter[str] = Counter()
        for path in sorted((BASE / "runtime/inputs").glob("*.json")):
            root = BASE / "run" / mode / path.stem
            result = json.loads((root / "result.json").read_bytes())
            rows = observations(root / "evidence", path.stem, result["rounds"])
            check = replay(root, json.loads(path.read_bytes()))
            if (
                check["verified_requests"] != check["requests"]
                or check["absent_citations"]
                or check["final_declared_gaps"] != check["gaps_with_all_records"]
                or check["gaps_with_failed_reads"]
            ):
                raise ValueError("unverified diagnosis")
            counts.update(check)
            counts["cases"] += 1
            events = [
                json.loads(line) for line in (root / "events.jsonl").read_bytes().splitlines()
            ]
            final = [e for e in events if e.get("kind") == "validated-diagnosis"][-1]
            for claim in final["candidates"]:
                gaps.update(classify(claim, rows))
        calls = published["calls"][mode]
        if (
            counts["cases"] != 30
            or counts["requests"] != calls["requests"]
            or counts["cited"] != calls["citation_occurrences"]
            or gaps.total() != counts["candidate_missing_items"]
        ):
            raise ValueError("incomplete reconstruction")
        arms[mode] = dict(counts=counts, final_topics=gaps)
    return dict(
        schema_version="discovery-context/1.0.0", score_sha256=published["score_sha256"], arms=arms
    )


if __name__ == "__main__":
    data = encode(asyncio.run(analyze()))
    if OUT.exists():
        if OUT.read_bytes() != data:
            raise ValueError("discovery context drift")
        print("Verified discovery context")
    else:
        with OUT.open("xb") as stream:
            stream.write(data)
