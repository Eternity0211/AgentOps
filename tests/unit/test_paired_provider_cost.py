"""Paired billing checks use measured calls and synthetic invoice amounts only."""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation.compare_billing import Allocation, ArmAllocation, Scenario
from evaluation.reconcile_billing import ARCHIVES, Invoice, Line, Scope, census
from scripts.paired_provider_cost import (
    ARMS,
    RUN,
    CaseShare,
    PairedAllocation,
    estimate,
    inventory,
    main,
    report,
)


def synthetic() -> Invoice:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    scope = Scope(
        provider="deepseek",
        currency="USD",
        archive_sha256=ARCHIVES[RUN][2],
        account_sha256="a" * 64,
        start=start,
        end=start + timedelta(hours=1),
    )
    lines = tuple(
        Line(
            **call.usage.model_dump(),
            line_sha256=f"{i:064x}",
            charged_at=start,
            amount_nanousd=0 if call.arm == "baseline" else 7,
        )
        for i, call in enumerate(census(RUN))
    )
    return Invoice(
        schema_version="fc8-invoice/1.0.0",
        scope=scope,
        lines=lines[::-1],
        source_sha256="b" * 64,
        total_nanousd=630,
    )


def test_measured_missing() -> None:
    result = report()
    assert result["verified_pairs"] == 90
    assert result["matched_requests"] is result["provider_per_attempt_and_valid"] is None


def test_shuffled_and_partial() -> None:
    invoice = synthetic()
    complete = report(invoice.scope, invoice)
    assert complete["matched_requests"] == 180
    stats = complete["provider_per_attempt_and_valid"]
    assert stats["delta_ci95_nanousd"] == ["7", "7"]
    assert stats["relative_fraction"] is None and stats["dearer"] == 90
    short = invoice.model_copy(
        update={"lines": invoice.lines[1:], "total_nanousd": 630 - invoice.lines[0].amount_nanousd}
    )
    incomplete = report(invoice.scope, short)
    assert (
        incomplete["matched_requests"] == 179
        and incomplete["provider_per_attempt_and_valid"] is None
    )
    assert complete["total_cost_ci95"] is None


def test_pairing_and_sign() -> None:
    pairs = [(i, i - 1) for i in range(1, 91)]
    stats = estimate(pairs)
    assert stats["cheaper"] == 90 and stats["delta_ci95_nanousd"] == ["-1", "-1"]
    assert stats["exact_sign_p"] == 2**-89
    assert estimate([(1, 1)] * 90)["exact_sign_p"] == 1


def test_cli_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "private-location"
    path.write_text(json.dumps({"secret": "private-marker"}))
    monkeypatch.setattr(sys, "argv", ["billing", "--scope", str(path)])
    with pytest.raises(SystemExit):
        main()
    out, err = capsys.readouterr()
    assert not out and "private-marker" not in err and "private-location" not in err


def breakdown(invoice: Invoice) -> PairedAllocation:
    rows = tuple(
        CaseShare(
            case_id=identity,
            arm=arm,
            infrastructure_nanousd=k if arm == "baseline" else 0,
            labor_seconds=1 if arm == "baseline" else 2 * k + 2,
        )
        for k, identity in enumerate(inventory())
        for arm in ARMS
    )
    primary = Scenario(
        allocation_rule_sha256="d" * 64,
        labor_rate_nanousd_per_hour=1800,
        arms=(
            ArmAllocation(arm="baseline", infrastructure_nanousd=4005, labor_seconds=90),
            ArmAllocation(arm="candidate", infrastructure_nanousd=0, labor_seconds=8190),
        ),
    )
    return PairedAllocation(
        schema_version="rcaeval-case-shares/1.0.0",
        source_sha256="e" * 64,
        shares=rows[::-1],
        allocation=Allocation(
            schema_version="fc8-allocation/1.0.0",
            scope=invoice.scope,
            infrastructure_receipt_sha256="f" * 64,
            labor_decision_sha256="a" * 64,
            infrastructure_pool_nanousd=4005,
            primary=primary,
            alternatives=(),
        ),
    )


def test_case_conservation_and_covariance() -> None:
    invoice = synthetic()
    data = breakdown(invoice)
    result = report(
        invoice.scope, invoice, PairedAllocation.model_validate_json(data.model_dump_json())
    )
    costs = result["primary_per_attempt_and_valid"]
    assert costs["infrastructure"]["absolute_nanousd"] == "-44.5"
    assert costs["labor"]["absolute_nanousd"] == "45"
    assert costs["total"]["baseline_nanousd"] == "45"
    assert costs["total"]["candidate_nanousd"] == "52.5"
    assert result["total_cost_ci95"] == ["7.5", "7.5"]
    assert costs["total"]["dearer"] == 90
    short = invoice.model_copy(
        update={"lines": invoice.lines[1:], "total_nanousd": 630 - invoice.lines[0].amount_nanousd}
    )
    for missing in (None, short):
        partial = report(invoice.scope, missing, data)
        assert partial["total_cost_ci95"] is None
        assert partial["primary_per_attempt_and_valid"]["total"] is None
        assert partial["primary_per_attempt_and_valid"]["labor"] == costs["labor"]


def test_reject_case_mismatches() -> None:
    invoice = synthetic()
    data = breakdown(invoice)
    first = data.shares[0]
    for changed in (
        data.shares[1],
        first.model_copy(update={"case_id": "unrelated"}),
        first.model_copy(update={"labor_seconds": 0}),
        first.model_copy(update={"infrastructure_nanousd": 1}),
    ):
        with pytest.raises(ValueError, match="case"):
            report(
                invoice.scope,
                invoice,
                data.model_copy(update={"shares": (changed, *data.shares[1:])}),
            )
    with pytest.raises(ValueError, match="scope"):
        report(invoice.scope.model_copy(update={"account_sha256": "b" * 64}), allocation=data)
    with pytest.raises(ValueError):
        PairedAllocation.model_validate_json(
            data.model_copy(update={"shares": data.shares[1:]}).model_dump_json()
        )
