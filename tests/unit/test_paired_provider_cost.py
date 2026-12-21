"""Paired billing checks use measured calls and synthetic invoice amounts only."""

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from evaluation.compare_billing import Allocation, ArmAllocation, Scenario
from evaluation.fetch_rcaeval import REVISION
from evaluation.rcaeval_contract import _case_id
from evaluation.reconcile_billing import ARCHIVES, Invoice, Line, Scope, census
from scripts import paired_provider_cost as billing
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


def test_correct_unit_denominators() -> None:
    hits = [(1, 0), (0, 1)]
    assert billing.per_correct([(2, 3)], [(0, 1)], 1) is None
    result = billing.per_correct([(1, 4), (5, 2)], hits, 2)
    assert result and result["baseline_nanousd"] == result["candidate_nanousd"] == "3"
    assert result["delta_ci95_nanousd"] is None
    with pytest.raises(ValueError):
        billing.per_correct([(2, 3)], hits, 1)
    coupled = billing.per_correct([(k, k + 2) for k in range(90)], [(1, 1)] * 90, 2)
    assert coupled and coupled["delta_ci95_nanousd"] == ["1", "1"]


def test_closed_score_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "cases.parquet"
    path.write_bytes(b"not the pinned index")
    with pytest.raises(ValueError, match="hash mismatch"):
        billing.correctness(path, [])
    records = [dict(dataset="RE2-TT", case=k, root_cause_service="x") for k in ("a", "b")]
    ids = [_case_id("RE2-TT", k, REVISION) for k in ("a", "b")]

    def pin_index(rows: list[dict[str, str]]) -> None:
        pq.write_table(pa.Table.from_pylist(rows), path)
        monkeypatch.setattr(billing, "INDEX_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())

    pin_index(records * 2)
    with pytest.raises(ValueError, match="duplicate"):
        billing.correctness(path, ids)
    pin_index(records)
    with pytest.raises(ValueError, match="coverage"):
        billing.correctness(path, ids[:1])
    files = {}

    def write(name: str, data: object) -> str:
        dest = tmp_path / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_text(json.dumps(data), encoding="utf-8")
        return hashlib.sha256(dest.read_bytes()).hexdigest()

    for i, identity in enumerate(ids):
        for j, arm in enumerate(ARMS):
            name = f"arms/{arm}/{identity}/result.json"
            files[name] = write(name, dict(output=dict(ranked_services=["x" if i == j else "y"])))
    for wins in (1, 0):
        metric = dict(
            metric_id="service_top_1", paired_test=dict(candidate_better=wins, baseline_better=1)
        )
        files["score.json"] = write(
            "score.json",
            dict(
                quality=dict(
                    task_index_sha256=billing.INDEX,
                    baseline=dict(top_1_correct=1),
                    candidate=dict(top_1_correct=1),
                    comparison=dict(metrics=[metric]),
                )
            ),
        )
        monkeypatch.setitem(
            ARCHIVES, RUN, (tmp_path, "manifest.json", write("manifest.json", files), {})
        )
        if wins:
            assert billing.correctness(path, ids[::-1]) == [(0, 1), (1, 0)]
        else:
            with pytest.raises(ValueError, match="frozen score"):
                billing.correctness(path, ids)


def test_per_correct_report(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    invoice = synthetic()
    monkeypatch.setattr(
        billing,
        "correctness",
        lambda path, ids: [(1, 1)] * 65 + [(1, 0)] + [(0, 1)] * 10 + [(0, 0)] * 14,
    )
    result = report(invoice.scope, invoice, breakdown(invoice), tmp_path)
    assert result["verified_top1"] == {"baseline": 66, "candidate": 75}
    assert result["per_correct"]["provider"]["candidate_nanousd"] == "8.4"
    assert result["provider_per_correct_ci95"] is not None
    assert result["per_correct"]["total"]["candidate_nanousd"] == "63"
    assert report(evaluator_index=tmp_path)["provider_per_correct_ci95"] is None
