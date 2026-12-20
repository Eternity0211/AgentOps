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
