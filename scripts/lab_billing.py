"""Offline attribution bounds for the 160-case diagnosis comparison."""

import argparse
import json
from pathlib import Path
from typing import Any

from evaluation.compare_billing import LAB, Allocation, Scenario, calculate, compare_costs
from evaluation.recall_batch import GRAPH, SINGLE
from evaluation.reconcile_billing import Invoice, Scope, census

from scripts.recall_billing import reconcile


def scenario_bounds(
    counts: dict[str, dict[str, int | None]],
    single: list[int],
    graph: list[int],
    scenario: Scenario | None,
    pool: int | None,
) -> dict[str, Any]:
    # Both extrema are attainable. Assigning the cheapest shared lines
    # to one arm leaves the most expensive lines for the other arm.
    def endpoint(i: int) -> dict[str, Any]:
        amounts = {SINGLE: single[1 - i], GRAPH: graph[i], "rules-only": None}
        result = calculate(counts, amounts, scenario, pool)
        delta: dict[str, Any] = result["differences"][f"{SINGLE}-to-{GRAPH}"]
        return delta

    low, high = endpoint(0), endpoint(1)

    def interval(metric: str, part: str, field: str) -> list[str] | None:
        a, b = low[metric][part][field], high[metric][part][field]
        return None if a is None or b is None else [a, b]

    return dict(
        rule_sha256=scenario.allocation_rule_sha256 if scenario else None,
        graph_minus_single={
            m: {k: {f: interval(m, k, f) for f in low[m][k]} for k in low[m]} for m in low
        },
    )


def report(
    scope: Scope | None = None, invoice: Invoice | None = None, allocation: Allocation | None = None
) -> dict[str, Any]:
    strict = compare_costs(LAB, scope, invoice, allocation)
    grouped = reconcile(strict["archive_sha256"], census(LAB), scope if invoice else None, invoice)
    single = grouped["arms"][SINGLE]["bounds_nanousd"]
    graph = grouped["arms"][GRAPH]["bounds_nanousd"]
    primary = None
    alternatives = []
    if single is not None and graph is not None:
        if invoice is None or any(
            single[1 - i] + graph[i] != invoice.total_nanousd for i in (0, 1)
        ):
            raise ValueError("invoice total mismatch")

        def bounds(scenario: Scenario | None) -> dict[str, Any]:
            return scenario_bounds(
                strict["denominators"],
                single,
                graph,
                scenario,
                allocation.infrastructure_pool_nanousd if allocation else None,
            )

        primary = bounds(allocation.primary if allocation else None)
        if allocation:
            alternatives = [bounds(s) for s in allocation.alternatives]
    return dict(
        schema_version="lab-attribution-bounds/1.0.0",
        run=LAB,
        archive_sha256=strict["archive_sha256"],
        denominators=strict["denominators"],
        unique_statement=strict["statement"],
        grouped_statement=grouped["statement"],
        model_arms=grouped["arms"],
        primary=primary,
        sensitivity_scenarios=alternatives,
        infrastructure_receipt_sha256=strict["infrastructure_receipt_sha256"],
        labor_decision_sha256=strict["labor_decision_sha256"],
        paired_confidence_intervals=None,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("scope", "invoice", "allocation"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    try:
        data = report(
            Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None,
            Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None,
            Allocation.model_validate_json(args.allocation.read_bytes())
            if args.allocation
            else None,
        )
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        parser.error("lab billing inputs rejected")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
