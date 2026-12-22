"""Offline verification of serialized diagnosis requests from the development archive."""

import asyncio
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from evaluation.autonomous_diagnosis import build_candidate_diagnosis_context
from evaluation.real_scoring import CAUSES
from evaluation.recall_model_arm import Recorder
from evaluation.recall_protocol import encode, sha
from evaluation.structured_model import ModelPurpose, fingerprint

from scripts.companion_gaps import coverage
from scripts.publish_companion import PUBLIC, publication
from scripts.run_companion import BASE, MODES

OUT = PUBLIC.with_name("companion-context.json")
Row = dict[str, Any]


def matches(context: Row, events: list[Row]) -> bool:
    if not 1 <= len(events) <= 2:
        raise ValueError("invalid diagnosis call count")
    context = {
        **context,
        "public_cause_taxonomy": list(CAUSES),
        "candidate_id_rule": (
            "Use exact public cause IDs for root-cause candidates. "
            "If unsupported, hand off with missing evidence."
        ),
        "historical_references": [],
    }
    repair = None
    for i, event in enumerate(events):
        if event["repair_attempt"] != i:
            raise ValueError("unexpected repair order")
        if i:
            first = events[0]
            if (
                first["status"] != "FAILED"
                or event["original_request_hash"] != first["request_hash"]
            ):
                raise ValueError("unbound repair")
            repair = dict(
                repair_attempt=1,
                original_request_hash=first["request_hash"],
                error_code=first["error_code"],
                schema_errors=first["schema_errors"],
            )
        payload = Recorder.request_payload(ModelPurpose.DIAGNOSE, context, repair=repair)
        wire = json.loads(payload["messages"][1]["content"])["context"]
        if wire != context:
            raise ValueError("serialized context changed")
        if fingerprint(payload) != event["request_hash"]:
            return False
    return True


def final_support(context: Row, report: Row, journal: Row) -> Counter[str]:
    """Use only admitted observations explicitly listed as support, never counter-evidence."""
    counts: Counter[str] = Counter()
    if (
        journal["report_hash"] != report["report_hash"]
        or journal["missing_count"] != report["missing_count"]
    ):
        raise ValueError("unbound diagnosis")
    for claim, decision in zip(journal["candidates"], report["candidates"], strict=True):
        support = set(claim["supporting"])
        counter = set(claim["counter"])
        missing = claim["missing_count"]
        if (
            claim["candidate_id"] != decision["candidate_id"]
            or support & counter
            or support | counter != set(decision["cited"])
            or not (support | counter).issubset(context["evidence_ids"])
            or type(missing) is not int
            or missing < 0
            or bool(missing) != ("MISSING_EVIDENCE_DECLARED" in decision["reasons"])
        ):
            raise ValueError("inconsistent candidate audit")
        if not missing:
            continue
        rows = [r for r in context["observations"] if r["id"] in support]
        counts["candidate_missing_items"] += missing
        counts["gaps_with_report_gap"] += int(report["missing_count"] > 0)
        counts["gaps_with_counter"] += int(bool(counter))
        counts["gaps_with_script_support_cited"] += int(
            coverage(rows, context["incident_id"], claim["candidate_id"]) == "script_supported"
        )
    return counts


def replay(root: Path, snapshot: Row) -> Counter[str]:
    evidence = root / "evidence"
    blobs = {
        sha(b): json.loads(b)
        for p in (evidence / "blobs").rglob("*")
        if p.is_file()
        for b in [p.read_bytes()]
    }
    result = json.loads((root / "result.json").read_bytes())
    diagnoses: list[Row] = []
    attempts: list[list[Row]] = []
    for line in (root / "events.jsonl").read_bytes().splitlines():
        event = json.loads(line)
        if event.get("kind") == "validated-diagnosis":
            diagnoses.append(event)
        if event.get("purpose") == "DIAGNOSE" and event.get("status") in ("FAILED", "SUCCEEDED"):
            if not event["repair_attempt"]:
                attempts.append([])
            attempts[-1].append(event)
    totals: Counter[str] = Counter()
    observations = []
    failed = {}
    for i, (events, report) in enumerate(zip(attempts, result["rounds"], strict=True)):
        manifest = evidence / ("evidence-records.json" if not i else f"evidence-records-{i}.json")
        for item in json.loads(manifest.read_bytes()):
            e = item["evidence"]
            if (
                e["incident_id"]["value"] != snapshot["instance_id"]
                or e["tenant_id"]["value"] != "local-evaluation"
            ):
                raise ValueError("foreign evidence")
            blob = blobs[e["content_hash"]["value"]]
            provenance = json.loads(blob["provenance"])
            source = next(
                q["value"] for q in e["normalized_query"]["parameters"] if q["name"] == "source"
            )
            observations.append(
                dict(
                    id=e["id"]["value"],
                    source=source,
                    summary=blob["summary"],
                    observed_from=datetime.fromisoformat(e["observed_from"]).isoformat(),
                    observed_to=datetime.fromisoformat(e["observed_to"]).isoformat(),
                )
            )
            if provenance.get("source_available") is False:
                failed[provenance["call_id"]] = dict(
                    source=source,
                    tool_name=provenance["tool"],
                    error_code=provenance["error_code"],
                    attempts=provenance["attempts"],
                )
        context = dict(
            incident_id=snapshot["instance_id"],
            alert=snapshot["alert"],
            **build_candidate_diagnosis_context(
                observations,
                failed,
                window_start=datetime.fromisoformat(snapshot["window_start"]),
                window_end=datetime.fromisoformat(snapshot["window_end"]),
            ),
        )
        totals["rounds"] += 1
        totals["requests"] += len(events)
        if not matches(context, events):
            totals["unmatched_rounds"] += 1
            continue
        if i == len(attempts) - 1:
            totals.update(final_support(context, report, diagnoses[i]))
        totals["verified_requests"] += len(events)
        totals["verified_rounds"] += 1
        totals["repairs"] += len(events) - 1
        budget = context["context_budget"]
        totals["observations"] += len(context["observations"])
        totals["unavailable_reads"] += len(context["unavailable_reads"])
        for field in (
            "excluded_evidence_ids",
            "excluded_compact_fact_evidence_ids",
            "temporally_excluded_evidence_ids",
        ):
            totals[field] += len(budget[field])
        for candidate in report["candidates"]:
            totals["cited"] += len(candidate["cited"])
            totals["absent_citations"] += len(
                set(candidate["cited"]) - set(context["evidence_ids"])
            )
            if i == len(attempts) - 1 and "MISSING_EVIDENCE_DECLARED" in candidate["reasons"]:
                totals["final_declared_gaps"] += 1
                totals["gaps_with_failed_reads"] += int(bool(failed))
                totals["gaps_with_all_records"] += int(
                    len(context["observations"]) == len(observations)
                )
    return totals


async def analyze() -> Row:
    published = await publication()
    if encode(published) != PUBLIC.read_bytes():
        raise ValueError("public score mismatch")
    arms = {}
    for mode in MODES:
        counts: Counter[str] = Counter()
        for path in sorted((BASE / "runtime/inputs").glob("*.json")):
            counts.update(replay(BASE / "run" / mode / path.stem, json.loads(path.read_bytes())))
            counts["cases"] += 1
        if counts["cases"] != 30:
            raise ValueError("incomplete cohort")
        if (
            counts["verified_rounds"] == counts["rounds"]
            and counts["cited"] != published["calls"][mode]["citation_occurrences"]
        ):
            raise ValueError("citation accounting mismatch")
        arms[mode] = counts
    return dict(
        schema_version="companion-context/1.1.0", score_sha256=published["score_sha256"], arms=arms
    )


if __name__ == "__main__":
    data = encode(asyncio.run(analyze()))
    with OUT.open("xb") as stream:
        stream.write(data)
