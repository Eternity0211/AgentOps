"""Offline FC8 paired provider costs for the published RCAEval v2 holdout."""

import argparse
import json
import random
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from evaluation.compare_billing import Allocation, ArmAllocation, compare_costs, difference, display
from evaluation.paired_comparison import _exact_two_sided_binomial
from evaluation.reconcile_billing import (
    ARCHIVES,
    ROOT,
    Digest,
    Invoice,
    Record,
    Scope,
    Usage,
    census,
    checked,
    reconcile,
)
from pydantic import Field

RUN = "rcaeval-v2"
INDEX = "23f3bf92017c7c1d5a5aeee61dd602832c8fe56c0505b3a0373ec5e24f554d5a"
ARMS = ("baseline", "candidate")


class CaseShare(ArmAllocation):
    case_id: str


class PairedAllocation(Record):
    schema_version: Literal["rcaeval-case-shares/1.0.0"]
    allocation: Allocation
    source_sha256: Digest
    shares: tuple[CaseShare, ...] = Field(min_length=180, max_length=180)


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


def estimate(pairs: list[tuple[int, int]], *, scale: int = 1) -> dict[str, Any]:
    count = len(pairs)
    divisor = count * scale
    left, right = (Fraction(sum(p[i] for p in pairs), divisor) for i in (0, 1))
    deltas = [b - a for a, b in pairs]
    cheaper = sum(d < 0 for d in deltas)
    dearer = sum(d > 0 for d in deltas)
    rng = random.Random(20261222)
    samples = sorted(sum(rng.choices(deltas, k=count)) for _ in range(10000))
    return dict(
        baseline_nanousd=display(left),
        candidate_nanousd=display(right),
        **difference(left, right),
        delta_ci95_nanousd=[display(Fraction(samples[i], divisor)) for i in (249, 9749)],
        cheaper=cheaper,
        dearer=dearer,
        tied=count - cheaper - dearer,
        exact_sign_p=_exact_two_sided_binomial(cheaper, dearer),
    )


def case_costs(
    data: PairedAllocation,
    scope: Scope | None,
    identities: list[str],
    linked: list[tuple[int, int]] | None,
) -> dict[str, Any]:
    # Reuse the aggregate checks for scope, pool, arms and each alternative.
    aggregate = compare_costs(RUN, scope, allocation=data.allocation)
    scenario = data.allocation.primary
    shares = {(s.case_id, s.arm): s for s in data.shares}
    if len(shares) != len(data.shares) or set(shares) != {(i, a) for i in identities for a in ARMS}:
        raise ValueError("invalid case coverage")
    for arm in scenario.arms:
        rows = [shares[i, arm.arm] for i in identities]
        if (
            sum(r.infrastructure_nanousd for r in rows) != arm.infrastructure_nanousd
            or sum(r.labor_seconds for r in rows) != arm.labor_seconds
        ):
            raise ValueError("case shares disagree with allocation")
    infra = []
    labor = []
    for identity in identities:
        a, b = (shares[identity, arm_name] for arm_name in ARMS)
        infra.append((a.infrastructure_nanousd, b.infrastructure_nanousd))
        rate = scenario.labor_rate_nanousd_per_hour
        labor.append((a.labor_seconds * rate, b.labor_seconds * rate))
    total = None
    if linked is not None:
        # Sum each case before resampling to preserve cross-component covariance.
        ticks = [
            ((p[0] + i[0]) * 3600 + work[0], (p[1] + i[1]) * 3600 + work[1])
            for p, i, work in zip(linked, infra, labor, strict=True)
        ]
        total = estimate(ticks, scale=3600)
    return dict(
        source_sha256=data.source_sha256,
        scenario_sha256=aggregate["primary"]["scenario_sha256"],
        infrastructure=estimate(infra),
        labor=estimate(labor, scale=3600),
        total=total,
    )


def report(
    scope: Scope | None = None,
    invoice: Invoice | None = None,
    allocation: PairedAllocation | None = None,
) -> dict[str, Any]:
    pairs = inventory()
    if scope and not invoice and not allocation:
        raise ValueError("missing billing input")
    joined = reconcile(RUN, census(RUN), scope if invoice else None, invoice)
    linked = None
    totals = [joined["arms"][a]["reconciled_model_nanousd"] for a in ARMS]
    comparison = None
    if invoice is not None and None not in totals:
        amounts = {line.key: line.amount_nanousd for line in invoice.lines}
        linked = [(amounts[p["baseline"].key], amounts[p["candidate"].key]) for p in pairs.values()]
        if [sum(p[i] for p in linked) for i in (0, 1)] != totals:
            raise ValueError("charge conservation mismatch")
        comparison = estimate(linked)
    costs = case_costs(allocation, scope, list(pairs), linked) if allocation else None
    return dict(
        schema_version="rcaeval-paired-provider-cost/1.1.0",
        archive_sha256=joined["archive_sha256"],
        verified_pairs=len(pairs),
        matched_requests=joined["statement"]["matched_lines"] if invoice else None,
        provider_per_attempt_and_valid=comparison,
        provider_per_correct_ci95=None,
        primary_per_attempt_and_valid=costs,
        total_cost_ci95=costs["total"]["delta_ci95_nanousd"] if costs and costs["total"] else None,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--invoice", type=Path)
    parser.add_argument("--case-shares", type=Path)
    args = parser.parse_args()
    try:
        data = report(
            Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None,
            Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None,
            PairedAllocation.model_validate_json(args.case_shares.read_bytes())
            if args.case_shares
            else None,
        )
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        parser.error("paired billing inputs rejected")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
