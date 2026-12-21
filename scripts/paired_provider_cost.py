"""Offline FC8 paired provider costs for the published RCAEval v2 holdout."""

import argparse
import json
import random
from fractions import Fraction
from pathlib import Path
from typing import Any

from evaluation.compare_billing import difference, display
from evaluation.paired_comparison import _exact_two_sided_binomial
from evaluation.reconcile_billing import (
    ARCHIVES,
    ROOT,
    Invoice,
    Scope,
    Usage,
    census,
    checked,
    reconcile,
)

RUN = "rcaeval-v2"
INDEX = "23f3bf92017c7c1d5a5aeee61dd602832c8fe56c0505b3a0373ec5e24f554d5a"
ARMS = ("baseline", "candidate")


def inventory() -> dict[str, dict[str, Usage]]:
    tasks = json.loads(checked(ROOT / "evaluation/rcaeval/v2/task-index.json", INDEX))["tasks"]
    root, manifest, digest, _ = ARCHIVES[RUN]
    files = json.loads(checked(root / manifest, digest))
    pairs = {}
    for task in tasks:
        if task["split_role"] != "HOLDOUT":
            continue
        identity = task["case_id"]
        if identity in pairs:
            raise ValueError("duplicate task")
        pair = {}
        for arm in ARMS:
            prefix = f"arms/{arm}/{identity}/"

            def read(name: str, prefix: str = prefix) -> bytes:
                return checked(root / (prefix + name), files[prefix + name])

            result = json.loads(read("result.json"))
            start, end = map(json.loads, read("events.jsonl").splitlines())
            usage = Usage(request_hash=end["request_hash"], **end["usage"])
            if not (
                result["case_id"] == result["output"]["case_id"] == identity
                and result["task_index_sha256"] == INDEX
                and result["arm"] == arm.upper()
                and result["failure"] is None
                and result["model_calls"] == 1
                and result["input_tokens"] == usage.input_tokens
                and result["output_tokens"] == usage.output_tokens
                and start["request_hash"] == usage.request_hash
                and end["status"] == "SUCCEEDED"
            ):
                raise ValueError("outcome and request mismatch")
            pair[arm] = usage
        pairs[identity] = pair
    if len(pairs) != 90 or len({u.key for pair in pairs.values() for u in pair.values()}) != 180:
        raise ValueError("incomplete or ambiguous pairs")
    return pairs


def estimate(pairs: list[tuple[int, int]]) -> dict[str, Any]:
    count = len(pairs)
    left, right = (Fraction(sum(p[i] for p in pairs), count) for i in (0, 1))
    deltas = [b - a for a, b in pairs]
    cheaper = sum(d < 0 for d in deltas)
    dearer = sum(d > 0 for d in deltas)
    rng = random.Random(20261222)
    samples = sorted(sum(rng.choices(deltas, k=count)) for _ in range(10000))
    return dict(
        baseline_nanousd=display(left),
        candidate_nanousd=display(right),
        **difference(left, right),
        delta_ci95_nanousd=[display(Fraction(samples[i], count)) for i in (249, 9749)],
        cheaper=cheaper,
        dearer=dearer,
        tied=count - cheaper - dearer,
        exact_sign_p=_exact_two_sided_binomial(cheaper, dearer),
    )


def report(scope: Scope | None = None, invoice: Invoice | None = None) -> dict[str, Any]:
    pairs = inventory()
    joined = reconcile(RUN, census(RUN), scope, invoice)
    totals = [joined["arms"][a]["reconciled_model_nanousd"] for a in ARMS]
    comparison = None
    if invoice is not None and None not in totals:
        amounts = {line.key: line.amount_nanousd for line in invoice.lines}
        linked = [(amounts[p["baseline"].key], amounts[p["candidate"].key]) for p in pairs.values()]
        if [sum(p[i] for p in linked) for i in (0, 1)] != totals:
            raise ValueError("charge conservation mismatch")
        comparison = estimate(linked)
    return dict(
        schema_version="rcaeval-paired-provider-cost/1.0.0",
        archive_sha256=joined["archive_sha256"],
        verified_pairs=len(pairs),
        matched_requests=joined["statement"]["matched_lines"] if invoice else None,
        provider_per_attempt_and_valid=comparison,
        provider_per_correct_ci95=None,
        total_cost_ci95=None,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--invoice", type=Path)
    args = parser.parse_args()
    try:
        data = report(
            Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None,
            Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None,
        )
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        parser.error("paired billing inputs rejected")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
