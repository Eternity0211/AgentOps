"""Offline FC8 paired provider costs for the published RCAEval v2 holdout."""

import argparse
import json
import random
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

import pyarrow.parquet as pq  # type: ignore[import-untyped]
from evaluation.compare_billing import Allocation, ArmAllocation, compare_costs, difference, display
from evaluation.fetch_rcaeval import INDEX_SHA256, REVISION
from evaluation.paired_comparison import _exact_two_sided_binomial
from evaluation.rcaeval_contract import _case_id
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


Pairs = list[tuple[int, int]]


def correctness(index: Path, identities: list[str]) -> Pairs:
    """Read only the hash-pinned evaluator index after verifying both archived arms."""
    table = pq.read_table(
        BytesIO(checked(index, INDEX_SHA256)), columns=["dataset", "case", "root_cause_service"]
    )
    labels = {}
    for row in table.to_pylist():
        if row["dataset"] != "RE2-TT":
            continue
        key = _case_id("RE2-TT", row["case"], REVISION)
        if key in labels:
            raise ValueError("duplicate evaluator case")
        labels[key] = row["root_cause_service"]
    if set(labels) != set(identities) or len(identities) != len(labels):
        raise ValueError("evaluator coverage mismatch")
    root, manifest, digest, _ = ARCHIVES[RUN]
    files = json.loads(checked(root / manifest, digest))

    def read(name: str) -> dict[str, Any]:
        obj: dict[str, Any] = json.loads(checked(root / name, files[name]))
        return obj

    hits = []
    for identity in identities:
        left, right = (
            read(f"arms/{arm}/{identity}/result.json")["output"]["ranked_services"][0]
            for arm in ARMS
        )
        hits.append((int(left == labels[identity]), int(right == labels[identity])))
    quality = read("score.json")["quality"]
    metric = next(m for m in quality["comparison"]["metrics"] if m["metric_id"] == "service_top_1")
    if (
        quality["task_index_sha256"] != INDEX
        or any(
            sum(row[i] for row in hits) != quality[a]["top_1_correct"] for i, a in enumerate(ARMS)
        )
        or hits.count((0, 1)) != metric["paired_test"]["candidate_better"]
        or hits.count((1, 0)) != metric["paired_test"]["baseline_better"]
    ):
        raise ValueError("paired correctness disagrees with frozen score")
    return hits


def per_correct(pairs: Pairs, hits: Pairs, scale: int) -> dict[str, Any] | None:
    """All attempted costs enter the numerator, including unsuccessful localizations."""
    rows = [(a, b, x, y) for (a, b), (x, y) in zip(pairs, hits, strict=True)]

    def ratios(sample: list[tuple[int, int, int, int]]) -> tuple[Fraction, Fraction] | None:
        a, b, x, y = map(sum, zip(*sample, strict=True))
        if not x or not y:
            return None
        return Fraction(a, x * scale), Fraction(b, y * scale)

    point = ratios(rows) if rows else None
    if point is None:
        return None
    rng = random.Random(20261222)
    draws = []
    for _ in range(10000):
        values = ratios(rng.choices(rows, k=len(rows)))
        if values is None:
            break
        draws.append(values[1] - values[0])
    draws.sort()
    return dict(
        baseline_nanousd=display(point[0]),
        candidate_nanousd=display(point[1]),
        **difference(*point),
        delta_ci95_nanousd=[display(draws[i]) for i in (249, 9749)]
        if len(draws) == 10000
        else None,
    )


def estimate(pairs: Pairs, *, scale: int = 1, hits: Pairs | None = None) -> dict[str, Any]:
    count = len(pairs)
    divisor = count * scale
    left, right = (Fraction(sum(p[i] for p in pairs), divisor) for i in (0, 1))
    deltas = [b - a for a, b in pairs]
    cheaper = sum(d < 0 for d in deltas)
    dearer = sum(d > 0 for d in deltas)
    rng = random.Random(20261222)
    samples = sorted(sum(rng.choices(deltas, k=count)) for _ in range(10000))
    return dict(
        **({"per_correct": per_correct(pairs, hits, scale)} if hits is not None else {}),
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
    hits: Pairs | None = None,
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
        total = estimate(ticks, scale=3600, hits=hits)
    return dict(
        source_sha256=data.source_sha256,
        scenario_sha256=aggregate["primary"]["scenario_sha256"],
        infrastructure=estimate(infra, hits=hits),
        labor=estimate(labor, scale=3600, hits=hits),
        total=total,
    )


def report(
    scope: Scope | None = None,
    invoice: Invoice | None = None,
    allocation: PairedAllocation | None = None,
    evaluator_index: Path | None = None,
) -> dict[str, Any]:
    pairs = inventory()
    hits = correctness(evaluator_index, list(pairs)) if evaluator_index is not None else None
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
        comparison = estimate(linked, hits=hits)
    costs = case_costs(allocation, scope, list(pairs), linked, hits) if allocation else None
    units: dict[str, Any] = {}
    if hits:
        parts = {
            "provider": comparison,
            **{key: costs[key] if costs else None for key in ("infrastructure", "labor", "total")},
        }
        units = {key: part.pop("per_correct") if part else None for key, part in parts.items()}
    provider = units.get("provider")
    return dict(
        schema_version="rcaeval-paired-provider-cost/1.2.0",
        verified_top1={arm: sum(r[i] for r in hits) for i, arm in enumerate(ARMS)}
        if hits
        else None,
        archive_sha256=joined["archive_sha256"],
        verified_pairs=len(pairs),
        matched_requests=joined["statement"]["matched_lines"] if invoice else None,
        provider_per_attempt_and_valid=comparison,
        per_correct=units or None,
        provider_per_correct_ci95=provider["delta_ci95_nanousd"] if provider else None,
        primary_per_attempt_and_valid=costs,
        total_cost_ci95=costs["total"]["delta_ci95_nanousd"] if costs and costs["total"] else None,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--invoice", type=Path)
    parser.add_argument("--case-shares", type=Path)
    parser.add_argument("--evaluator-index", type=Path)
    args = parser.parse_args()
    try:
        data = report(
            Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None,
            Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None,
            PairedAllocation.model_validate_json(args.case_shares.read_bytes())
            if args.case_shares
            else None,
            args.evaluator_index,
        )
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        parser.error("paired billing inputs rejected")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
