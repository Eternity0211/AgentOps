"""Post-run, evaluator-only analysis of the sealed development evidence."""

import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS
from evaluation.recall_protocol import encode, sha
from evaluation.recall_script import diagnose

from scripts.publish_companion import PUBLIC, publication
from scripts.run_companion import BASE, MODES

OUT = PUBLIC.with_name("companion-gaps.json")
SOURCES = {"LOG": "logs", "METRIC": "metrics", "TRACE": "traces"}


def observations(root: Path, identity: str, rounds: list[dict[str, Any]]) -> list[dict[str, str]]:
    paths = [
        root / ("evidence-records.json" if i == 0 else f"evidence-records-{i}.json")
        for i in range(len(rounds))
    ]
    if not 1 <= len(paths) <= 2 or set(root.glob("evidence-records*.json")) != set(paths):
        raise ValueError("evidence round mismatch")
    blobs = {
        sha(b): b for p in (root / "blobs").rglob("*") if p.is_file() for b in [p.read_bytes()]
    }
    rows = []
    ids = set()
    for records, report in zip(paths, rounds, strict=True):
        for item in json.loads(records.read_bytes()):
            e = item["evidence"]
            ref = e["id"]["value"]
            if (
                ref in ids
                or e["incident_id"]["value"] != identity
                or e["tenant_id"]["value"] != "local-evaluation"
                or e["artifact_id"] != item["artifact"]["id"]
                or e["content_hash"] != item["artifact"]["content_hash"]
            ):
                raise ValueError("invalid evidence binding")
            ids.add(ref)
            raw = blobs.get(e["content_hash"]["value"])
            if raw is None:
                raise ValueError("evidence blob mismatch")
            source = SOURCES.get(e["source_type"])
            if source and e["prompt_injection_status"] == "NONE":
                rows.append(dict(id=ref, source=source, summary=json.loads(raw)["summary"]))
        for candidate in report["candidates"]:
            if not set(candidate["cited"]).issubset(ids):
                raise ValueError("unavailable evidence citation")
    return rows


def coverage(rows: list[dict[str, str]], identity: str, cause: str) -> str:
    sources = set()
    for r in rows:
        values = json.loads(r["summary"])
        if (
            isinstance(values, list)
            and len(values) == 1
            and isinstance(values[0], dict)
            and values[0].get("service") == FAULT_TARGETS[cause]
        ):
            sources.add(r["source"])
    if "metrics" not in sources:
        return "logs_only" if "logs" in sources else "neither"
    if "logs" not in sources:
        return "metrics_only"
    if cause == "memory-leak" and "traces" not in sources:
        return "missing_memory_trace"
    report = diagnose(
        dict(incident_id=identity, observations=rows, evidence_ids=[r["id"] for r in rows])
    )
    if any(c["candidate_id"] == cause and not c["missing_evidence"] for c in report["candidates"]):
        return "script_supported"
    return "other"


def outcome(result: dict[str, Any], fallback: bool, cause: str) -> str:
    if result["status"] != "SUCCEEDED":
        return "failed"
    if fallback:
        return "fallback"
    candidates = result["rounds"][-1]["candidates"]
    if not candidates:
        return "no_candidate"
    first = candidates[0]
    if first["candidate_id"] != cause:
        return "wrong"
    if first["outcome"] == "PASS":
        return "passed"
    if "MISSING_EVIDENCE_DECLARED" in first["reasons"]:
        return "declared_gap"
    return "other_refusal"


async def analyze() -> dict[str, Any]:
    published = await publication()
    if PUBLIC.read_bytes() != encode(published):
        raise ValueError("public score drift")
    labels = json.loads((BASE / "evaluator/labels.json").read_bytes())
    groups = {}
    manifests = 0
    citations = 0
    for mode in MODES:
        counts: dict[str, Counter[str]] = {}
        controls = 0
        for label in labels:
            identity = label["instance_id"]
            root = BASE / "run" / mode / identity
            result = json.loads((root / "result.json").read_bytes())
            rounds = result["rounds"]
            rows = observations(root / "evidence", identity, rounds)
            manifests += len(rounds)
            citations += sum(len(c["cited"]) for r in rounds for c in r["candidates"])
            cause = label["expected_root_cause"]
            if not cause:
                controls += 1
                continue
            fallback = any(
                json.loads(line).get("kind") == "terminal-diagnosis-fallback"
                for line in (root / "events.jsonl").read_bytes().splitlines()
            )
            key = outcome(result, fallback, cause)
            counts.setdefault(key, Counter())[coverage(rows, identity, cause)] += 1
        if controls != 12 or sum(c.total() for c in counts.values()) != 18:
            raise ValueError("incomplete development cohort")
        groups[mode] = counts
    if citations != sum(c["citation_occurrences"] for c in published["calls"].values()):
        raise ValueError("citation count mismatch")
    return dict(
        schema_version="companion-gaps/1.1.0",
        manifests=manifests,
        verified_citations=citations,
        score_sha256=published["score_sha256"],
        faults=groups,
    )


if __name__ == "__main__":
    data = encode(asyncio.run(analyze()))
    with OUT.open("xb") as stream:
        stream.write(data)
