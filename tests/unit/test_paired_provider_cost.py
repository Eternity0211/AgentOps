"""Paired billing checks use measured calls and synthetic invoice amounts only."""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation.reconcile_billing import ARCHIVES, Invoice, Line, Scope, census
from scripts.paired_provider_cost import RUN, estimate, main, report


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
