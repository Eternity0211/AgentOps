"""FC8 aggregate cost units, using only authenticated archive digests and supplied amounts."""

import argparse
import hashlib
import json
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from evaluation.reconcile_billing import (
    ARCHIVES,
    Digest,
    Invoice,
    Nonnegative,
    Record,
    Scope,
    census,
    checked,
    reconcile,
)

LAB = "confirmation-v2"
ARMS = {
    LAB: ("rules-only", "single-agent", "controlled-graph"),
    "rcaeval-v2": ("baseline", "candidate"),
}


class ArmAllocation(Record):
    arm: str
    infrastructure_nanousd: Nonnegative
    labor_seconds: Nonnegative


class Scenario(Record):
    allocation_rule_sha256: Digest
    labor_rate_nanousd_per_hour: Nonnegative
    arms: tuple[ArmAllocation, ...]


class Allocation(Record):
    schema_version: Literal["fc8-allocation/1.0.0"]
    scope: Scope
    infrastructure_receipt_sha256: Digest
    labor_decision_sha256: Digest
    infrastructure_pool_nanousd: Nonnegative
    primary: Scenario
    alternatives: tuple[Scenario, ...] = Field(max_length=32)


def denominators(run: str) -> dict[str, dict[str, int | None]]:
    root, manifest, digest, _ = ARCHIVES[run]
    index = json.loads(checked(root / manifest, digest))
    file = "analysis/score.json" if run == LAB else "score.json"
    frozen = json.loads(checked(root / file, index[file]))
    result: dict[str, dict[str, int | None]] = {}
    for arm in ARMS[run]:
        if run == LAB:
            row = frozen["arms"][arm]
            attempted = row["fault_denominator"] + row["control_denominator"]
            valid = row["valid_outputs"]["numerator"]
            correct = row["top1"]
        else:
            row = frozen["quality"][arm]
            attempted, valid, correct = (
                row["total_cases"],
                row["valid_outputs"],
                row["top_1_correct"],
            )
        result[arm] = {
            "attempt": attempted,
            "valid_output": valid,
            "correct_top1": correct,
            "safe_recovery": None,
        }
    return result


def display(n: Fraction | None) -> str | None:
    if n is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 18
        return str(Decimal(n.numerator) / Decimal(n.denominator))


def difference(left: Fraction | None, right: Fraction | None) -> dict[str, str | None]:
    delta = None if left is None or right is None else right - left
    return {
        "absolute_nanousd": display(delta),
        "relative_fraction": display(delta / left if delta is not None and left else None),
    }


def calculate(
    counts: dict[str, dict[str, int | None]],
    models: dict[str, int | None],
    scenario: Scenario | None,
    pool: int | None,
) -> dict[str, Any]:
    by_arm = {a.arm: a for a in scenario.arms} if scenario else {}
    if scenario and (
        set(by_arm) != set(counts)
        or len(by_arm) != len(scenario.arms)
        or sum(a.infrastructure_nanousd for a in by_arm.values()) != pool
    ):
        raise ValueError("invalid arm coverage or shared allocation")
    units: dict[str, dict[str, dict[str, Fraction | None]]] = {}
    amounts = {}
    for arm, denoms in counts.items():
        charge = models[arm]
        model = None if charge is None else Fraction(charge)
        infra = Fraction(by_arm[arm].infrastructure_nanousd) if scenario else None
        labor = (
            Fraction(by_arm[arm].labor_seconds * scenario.labor_rate_nanousd_per_hour, 3600)
            if scenario
            else None
        )
        total = (
            model + infra + labor
            if model is not None and infra is not None and labor is not None
            else None
        )
        parts = {"provider": model, "infrastructure": infra, "labor": labor, "total": total}
        amounts[arm] = {k: display(v) for k, v in parts.items()}
        units[arm] = {
            metric: {k: v / n if n and v is not None else None for k, v in parts.items()}
            for metric, n in denoms.items()
        }
    comparisons = {}
    for left, right in combinations(counts, 2):
        comparisons[f"{left}-to-{right}"] = {
            metric: {k: difference(v, units[right][metric][k]) for k, v in parts_left.items()}
            for metric, parts_left in units[left].items()
        }
    return {
        "rule_sha256": scenario.allocation_rule_sha256 if scenario else None,
        "scenario_sha256": hashlib.sha256(scenario.model_dump_json().encode()).hexdigest()
        if scenario
        else None,
        "amounts_nanousd": amounts,
        "unit_nanousd": {
            arm: {m: {k: display(v) for k, v in parts.items()} for m, parts in values.items()}
            for arm, values in units.items()
        },
        "differences": comparisons,
    }


def compare_costs(
    run: str,
    scope: Scope | None = None,
    invoice: Invoice | None = None,
    allocation: Allocation | None = None,
) -> dict[str, Any]:
    if (scope is None) != (invoice is None and allocation is None):
        raise ValueError("missing independent scope or source")
    if allocation and (
        scope != allocation.scope
        or allocation.scope.start >= allocation.scope.end
        or allocation.scope.archive_sha256 != ARCHIVES[run][2]
    ):
        raise ValueError("allocation scope mismatch")
    billing = reconcile(run, census(run), scope if invoice else None, invoice)
    models = {arm: row["reconciled_model_nanousd"] for arm, row in billing["arms"].items()}
    counts = denominators(run)
    pool = allocation.infrastructure_pool_nanousd if allocation else None
    primary = calculate(counts, models, allocation.primary if allocation else None, pool)
    alternatives = (
        [calculate(counts, models, s, pool) for s in allocation.alternatives] if allocation else []
    )
    return {
        "schema_version": "fc8-cost-units/1.0.0",
        "run": run,
        "archive_sha256": ARCHIVES[run][2],
        "task": "diagnosis" if run == LAB else "service_localization",
        "denominators": counts,
        "statement": billing["statement"],
        "infrastructure_receipt_sha256": allocation.infrastructure_receipt_sha256
        if allocation
        else None,
        "labor_decision_sha256": allocation.labor_decision_sha256 if allocation else None,
        "primary": primary,
        "sensitivity_scenarios": alternatives,
        "paired_confidence_intervals": None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", choices=ARMS)
    for name in ("scope", "invoice", "allocation"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    try:
        scope = Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None
        invoice = Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None
        allocation = (
            Allocation.model_validate_json(args.allocation.read_bytes())
            if args.allocation
            else None
        )
        result = compare_costs(args.run, scope, invoice, allocation)
    except (ValueError, OSError):
        parser.error("invalid archive or private cost inputs")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
