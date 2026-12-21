"""Publish only deterministic aggregate measurements after the private score is sealed."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.recall_batch import GRAPH, SINGLE, collect
from evaluation.recall_protocol import BASE, DATA, LABELS, LIMIT, RUN, encode, sha, verify
from evaluation.score_recall_batch import score


def inventory(root: Path, arm: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    totals: Counter[str] = Counter()
    for row in results:
        if row["mode"] != arm:
            continue
        path = root / arm / row["instance_id"] / "events.jsonl"
        events = (
            [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []
        )
        starts = [e for e in events if e.get("status") == "STARTED"]
        ends = [e for e in events if e.get("status") in ("SUCCEEDED", "FAILED")]
        if any(e["purpose"] not in ("PLAN", "DIAGNOSE") for e in starts):
            raise ValueError("unexpected model purpose")
        if len(starts) > 6 or len(ends) > len(starts):
            raise ValueError("call accounting mismatch")
        totals["requests"] += len(starts)
        totals["incomplete"] += len(starts) - len(ends)
        totals["repair_requests"] += sum(e["repair_attempt"] for e in starts)
        totals["reads"] += sum(e.get("event_type") == "tool.call_started" for e in events)
        for event in ends:
            if event["status"] == "FAILED":
                code = event["error_code"]
                statuses[
                    code
                    if code
                    in {
                        "TIMEOUT",
                        "INVALID_RESPONSE",
                        "UNKNOWN_REFERENCE",
                        "INVALID_USAGE",
                        "INCOMPLETE_OUTPUT",
                        "INVALID_SCHEMA",
                        "TRANSPORT_ERROR",
                        "UNCLASSIFIED_CALL_FAILURE",
                    }
                    else "OTHER"
                ] += 1
            usage = event["usage"]
            if usage is not None:
                totals["with_usage"] += 1
                totals["input_tokens"] += usage["prompt_tokens"]
                totals["output_tokens"] += usage["completion_tokens"]
        for report in row.get("rounds", []):
            for candidate in report["candidates"]:
                totals["citation_occurrences"] += len(candidate["cited"])
                totals["unresolved"] += len(candidate["unresolved"])
    return dict(
        requests=totals["requests"],
        failed_calls=dict(statuses),
        incomplete=totals["incomplete"],
        repair_requests=totals["repair_requests"],
        reads=totals["reads"],
        citation_occurrences=totals["citation_occurrences"],
        unresolved=totals["unresolved"],
        with_usage=totals["with_usage"],
        known_input_tokens=totals["input_tokens"],
        known_output_tokens=totals["output_tokens"],
        known_rate_card_nanousd=300 * totals["input_tokens"] + 1200 * totals["output_tokens"],
        billed_nanousd=None,
    )


def publication() -> dict[str, Any]:
    protocol, pins = verify()
    raw = (BASE / "score.json").read_bytes()
    args = DATA, RUN, pins["index"], protocol
    results = collect(*args, kind="EXTERNAL")
    if len(results) != 600:
        raise ValueError("incomplete batch")
    fresh = score(*args, LABELS, pins["labels_sha256"], kind="EXTERNAL")
    if encode(fresh) != raw:
        raise ValueError("private score drift")
    calls = {arm: inventory(RUN, arm, results) for arm in (SINGLE, GRAPH)}
    if sum(c["requests"] for c in calls.values()) > LIMIT:
        raise ValueError("provider ceiling exceeded")
    return dict(
        schema_version="recall-aggregate/1.0.0",
        private_score_sha256=sha(raw),
        calls=calls,
        **{
            k: fresh[k]
            for k in (
                "transport",
                "protocol_hash",
                "attempts",
                "failures",
                "fallbacks",
                "gate_reasons",
                "metrics",
            )
        },
        primary=fresh["primary"]["result"],
    )


if __name__ == "__main__":
    data = publication()
    with Path("evaluation/recall_confirmation/aggregate-v2.json").open("xb") as stream:
        stream.write(encode(data))
