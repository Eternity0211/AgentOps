"""Offline joins against synthetic charge lines and immutable measured usage."""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation.reconcile_billing import (
    ARCHIVES,
    ROOT,
    Call,
    Invoice,
    Line,
    Scope,
    census,
    checked,
    main,
    reconcile,
)

BENCH = "rcaeval-v2"
LAB = "confirmation-v2"


def synthetic(name: str, calls: list[Call]) -> Invoice:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    scope = Scope(
        provider="deepseek",
        currency="USD",
        archive_sha256=ARCHIVES[name][2],
        start=start,
        end=start + timedelta(hours=1),
        account_sha256="a" * 64,
    )
    lines = tuple(
        Line(**c.usage.model_dump(), line_sha256=f"{i:064x}", charged_at=start, amount_nanousd=i)
        for i, c in enumerate(calls, 1)
    )
    return Invoice(
        schema_version="fc8-invoice/1.0.0",
        source_sha256="b" * 64,
        scope=scope,
        lines=lines,
        total_nanousd=sum(line.amount_nanousd for line in lines),
    )


@pytest.mark.parametrize("name", [BENCH, LAB])
def test_pinned_usage_without_invoice(name: str) -> None:
    calls = census(name)
    report = reconcile(name, calls)
    assert report == json.loads((ROOT / f"evaluation/billing/v1/{name}.json").read_bytes())
    assert report["statement"] is None
    for row in report["arms"].values():
        assert row["matched_nanousd"] is row["reconciled_model_nanousd"] is None
    assert sum(c.failed for c in calls) == (7 if name == LAB else 0)
    with pytest.raises(ValueError):
        reconcile(name, calls[:-1])


@pytest.mark.parametrize("name", [BENCH, LAB])
def test_unordered_invoice_preserves_collisions(name: str) -> None:
    calls = census(name)
    invoice = synthetic(name, calls)
    report = reconcile(
        name, calls, invoice.scope, invoice.model_copy(update={"lines": invoice.lines[::-1]})
    )
    statement = report["statement"]
    assert statement["matched_nanousd"] + statement["unmatched_nanousd"] == invoice.total_nanousd
    assert statement["unmatched_lines"] == (66 if name == LAB else 0)
    assert statement["matched_lines"] == (694 if name == LAB else 180)
    if name == LAB:
        assert all(row["reconciled_model_nanousd"] is None for row in report["arms"].values())
    else:
        for arm, row in report["arms"].items():
            assert row["reconciled_model_nanousd"] == sum(
                i for i, c in enumerate(calls, 1) if c.arm == arm
            )


@pytest.mark.parametrize(
    "case",
    [
        "account",
        "window",
        "outside",
        "duplicate",
        "total",
        "archive",
        "partial",
        "usage",
        "collision",
    ],
)
def test_refuse_or_report_unmatched(case: str) -> None:
    calls = census(BENCH)
    inv = synthetic(BENCH, calls)
    scope = inv.scope
    first, second, *rest = inv.lines
    if case == "account":
        scope = scope.model_copy(update={"account_sha256": "f" * 64})
    elif case == "window":
        scope = scope.model_copy(update={"start": scope.start - timedelta(minutes=1)})
    elif case == "archive":
        scope = scope.model_copy(update={"archive_sha256": ARCHIVES[LAB][2]})
        inv = inv.model_copy(update={"scope": scope})
    elif case == "total":
        inv = inv.model_copy(update={"total_nanousd": 0})
    elif case == "outside":
        first = first.model_copy(update={"charged_at": scope.end})
    elif case == "duplicate":
        first = first.model_copy(update={"line_sha256": second.line_sha256})
    elif case == "usage":
        first = first.model_copy(update={"input_tokens": 0})
    elif case == "collision":
        first = second.model_copy(update={"line_sha256": first.line_sha256, "amount_nanousd": 1})
    inv = inv.model_copy(update={"lines": (first, second, *rest)})
    if case == "partial":
        inv = inv.model_copy(
            update={"lines": inv.lines[1:], "total_nanousd": inv.total_nanousd - 1}
        )
    if case in {"partial", "usage", "collision"}:
        result = reconcile(BENCH, calls, scope, inv)
        assert (
            result["statement"]["unmatched_nanousd"]
            == {"partial": 0, "usage": 1, "collision": 3}[case]
        )
        assert sum(r["unmatched_requests"] for r in result["arms"].values()) == (
            2 if case == "collision" else 1
        )
        assert all(r["reconciled_model_nanousd"] is None for r in result["arms"].values())
    else:
        with pytest.raises(ValueError):
            reconcile(BENCH, calls, scope, inv)


def test_private_file_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    invoice = synthetic(BENCH, census(BENCH))
    scope = tmp_path / "scope.json"
    export = tmp_path / "invoice.json"
    scope.write_text(invoice.scope.model_dump_json())
    export.write_text(invoice.model_dump_json())
    monkeypatch.setattr(
        sys, "argv", ["billing", BENCH, "--scope", str(scope), "--invoice", str(export)]
    )
    main()
    assert json.loads(capsys.readouterr().out)["statement"]["invoice_match_rate"] == 1
    export.write_text('{"unexpected":"private-marker"}')
    with pytest.raises(SystemExit):
        main()
    captured = capsys.readouterr()
    assert "private-marker" not in captured.err and not captured.out
    with pytest.raises(ValueError):
        checked(export, "0" * 64)


@pytest.mark.parametrize("name", [BENCH, LAB])
def test_archive_cost_denominators(name: str) -> None:
    from evaluation.compare_billing import compare_costs

    report = compare_costs(name)
    published = json.loads((ROOT / f"evaluation/billing/v1/{name}-denominators.json").read_bytes())
    assert {k: report[k] for k in ("run", "archive_sha256", "task", "denominators")} == published
    assert all(
        value is None
        for group in report["primary"]["amounts_nanousd"].values()
        for value in group.values()
    )
    if name == LAB:
        assert report["denominators"]["rules-only"] == dict(
            attempt=160, valid_output=150, correct_top1=0, safe_recovery=None
        )
        assert report["denominators"]["controlled-graph"]["correct_top1"] == 47
    else:
        assert report["task"] == "service_localization"
        assert report["denominators"]["candidate"]["correct_top1"] == 75


def test_private_allocation_costs_and_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from evaluation.compare_billing import Allocation, ArmAllocation, Scenario, compare_costs
    from evaluation.compare_billing import main as compare_main

    inv = synthetic(BENCH, census(BENCH))
    baseline = ArmAllocation(arm="baseline", infrastructure_nanousd=90, labor_seconds=0)
    candidate = ArmAllocation(arm="candidate", infrastructure_nanousd=180, labor_seconds=90)
    primary = Scenario(
        allocation_rule_sha256="a" * 64,
        labor_rate_nanousd_per_hour=3600,
        arms=(candidate, baseline),
    )
    alternate = primary.model_copy(update={"labor_rate_nanousd_per_hour": 7200})
    allocation = Allocation(
        schema_version="fc8-allocation/1.0.0",
        scope=inv.scope,
        infrastructure_receipt_sha256="d" * 64,
        labor_decision_sha256="e" * 64,
        infrastructure_pool_nanousd=270,
        primary=primary,
        alternatives=(alternate,),
    )
    report = compare_costs(BENCH, inv.scope, inv, allocation)
    units = report["primary"]["unit_nanousd"]
    assert units["candidate"]["attempt"]["labor"] == "1"
    assert units["candidate"]["correct_top1"]["labor"] == "1.2"
    assert units["candidate"]["safe_recovery"]["total"] is None
    assert (
        report["sensitivity_scenarios"][0]["unit_nanousd"]["candidate"]["attempt"]["labor"] == "2"
    )
    diff = report["primary"]["differences"]["baseline-to-candidate"]["attempt"]
    assert diff["labor"] == {"absolute_nanousd": "1", "relative_fraction": None}
    assert diff["infrastructure"] == {"absolute_nanousd": "1", "relative_fraction": "1"}
    assert (
        sum(int(group["total"]) for group in report["primary"]["amounts_nanousd"].values())
        == inv.total_nanousd + 270 + 90
    )
    for partial in (
        compare_costs(BENCH, inv.scope, allocation=allocation),
        compare_costs(BENCH, inv.scope, inv),
    ):
        assert partial["primary"]["unit_nanousd"]["candidate"]["attempt"]["total"] is None
    args = ["compare", BENCH]
    for key, obj in (("invoice", inv), ("scope", inv.scope), ("allocation", allocation)):
        path = tmp_path / f"{key}.json"
        path.write_text(obj.model_dump_json())
        args.extend(["--" + key, str(path)])
    monkeypatch.setattr(sys, "argv", args)
    compare_main()
    assert json.loads(capsys.readouterr().out) == report
    for change in (
        {"scope": inv.scope.model_copy(update={"account_sha256": "b" * 64})},
        {"infrastructure_pool_nanousd": 269},
        {"primary": primary.model_copy(update={"arms": (baseline, baseline, candidate)})},
        {"alternatives": (primary.model_copy(update={"arms": (candidate,)}),)},
    ):
        with pytest.raises(ValueError):
            compare_costs(BENCH, inv.scope, inv, allocation.model_copy(update=change))


def test_zero_success_and_unresolved_provider_cost() -> None:
    from evaluation.compare_billing import Allocation, ArmAllocation, Scenario, compare_costs

    inv = synthetic(LAB, census(LAB))
    primary = Scenario(
        allocation_rule_sha256="1" * 64,
        labor_rate_nanousd_per_hour=1,
        arms=tuple(
            ArmAllocation(arm=arm, infrastructure_nanousd=1, labor_seconds=1)
            for arm in ("rules-only", "single-agent", "controlled-graph")
        ),
    )
    allocation = Allocation(
        schema_version="fc8-allocation/1.0.0",
        scope=inv.scope,
        infrastructure_receipt_sha256="2" * 64,
        labor_decision_sha256="3" * 64,
        infrastructure_pool_nanousd=3,
        primary=primary,
        alternatives=(),
    )
    report = compare_costs(LAB, inv.scope, inv, allocation)
    assert report["statement"]["unmatched_lines"] == 66
    units = report["primary"]["unit_nanousd"]
    assert units["rules-only"]["correct_top1"]["infrastructure"] is None
    assert units["rules-only"]["valid_output"]["infrastructure"] is not None
    assert all(row["attempt"]["total"] is None for row in units.values())


def test_lab_attribution_bounds() -> None:
    from collections import Counter
    from fractions import Fraction

    from evaluation.compare_billing import Allocation, ArmAllocation, Scenario, display
    from scripts.lab_billing import report

    calls = census(LAB)
    inv = synthetic(LAB, calls)
    keys = Counter(c.usage.key for c in calls)
    lines = tuple(
        line.model_copy(
            update={
                "amount_nanousd": 1
                if keys[line.key] == 1
                else 2 * int(call.arm == "controlled-graph")
            }
        )
        for line, call in zip(inv.lines, calls, strict=True)
    )
    assert sum(line.amount_nanousd for line in lines) == 760
    inv = inv.model_copy(update={"lines": lines[::-1], "total_nanousd": 760})
    primary = Scenario(
        allocation_rule_sha256="1" * 64,
        labor_rate_nanousd_per_hour=3600,
        arms=tuple(
            ArmAllocation(
                arm=arm, infrastructure_nanousd=1, labor_seconds=int(arm == "controlled-graph")
            )
            for arm in ("rules-only", "single-agent", "controlled-graph")
        ),
    )
    data = Allocation(
        schema_version="fc8-allocation/1.0.0",
        scope=inv.scope,
        infrastructure_receipt_sha256="2" * 64,
        labor_decision_sha256="3" * 64,
        infrastructure_pool_nanousd=3,
        primary=primary,
        alternatives=(primary.model_copy(update={"labor_rate_nanousd_per_hour": 7200}),),
    )
    result = report(inv.scope, inv, data)
    assert result["unique_statement"]["matched_lines"] == 694
    assert result["grouped_statement"]["covered_requests"] == 760
    assert result["model_arms"]["single-agent"]["bounds_nanousd"] == [289, 355]
    assert result["model_arms"]["controlled-graph"]["bounds_nanousd"] == [405, 471]
    delta = result["primary"]["graph_minus_single"]
    assert delta["attempt"]["provider"]["absolute_nanousd"] == ["0.3125", "1.1375"]
    assert delta["attempt"]["provider"]["relative_fraction"] == [
        display(Fraction(50, 355)),
        display(Fraction(182, 289)),
    ]
    assert delta["correct_top1"]["provider"]["absolute_nanousd"] == [
        display(Fraction(405, 47) - Fraction(355, 14)),
        display(Fraction(471, 47) - Fraction(289, 14)),
    ]
    assert delta["valid_output"]["total"]["absolute_nanousd"] == ["0.31875", "1.14375"]
    assert result["sensitivity_scenarios"][0]["graph_minus_single"]["attempt"]["total"][
        "absolute_nanousd"
    ] == ["0.325", "1.15"]
    assert delta["safe_recovery"]["total"]["absolute_nanousd"] is None
    assert result["paired_confidence_intervals"] is None


def test_lab_missing_or_zero() -> None:
    from scripts.lab_billing import report

    assert report()["primary"] is None
    inv = synthetic(LAB, census(LAB))
    short = inv.model_copy(
        update={
            "lines": inv.lines[1:],
            "total_nanousd": inv.total_nanousd - inv.lines[0].amount_nanousd,
        }
    )
    assert report(inv.scope, short)["primary"] is None
    zero = inv.model_copy(
        update={
            "lines": tuple(line.model_copy(update={"amount_nanousd": 0}) for line in inv.lines),
            "total_nanousd": 0,
        }
    )
    result = report(inv.scope, zero)
    costs = result["primary"]["graph_minus_single"]["attempt"]
    assert costs["provider"] == dict(absolute_nanousd=["0", "0"], relative_fraction=None)
    assert costs["total"]["absolute_nanousd"] is None
    assert result["model_arms"]["single-agent"]["provider_nanousd"] == 0
    with pytest.raises(ValueError):
        report(inv.scope.model_copy(update={"account_sha256": "f" * 64}), inv)
