"""The production acceptance runner remains cross-platform and credential-safe."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts import run_production_acceptance
from scripts.run_production_acceptance import AcceptanceFailure, _write_secret


def test_acceptance_secret_uses_exact_utf8_lf_on_every_platform(tmp_path: Path) -> None:
    target = tmp_path / "secret"

    _write_secret(target, "bounded-value")

    assert target.read_bytes() == b"bounded-value\n"


def test_acceptance_cli_failure_is_content_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*, skip_build: bool) -> None:
        assert not skip_build
        raise AcceptanceFailure("private-token-value")

    monkeypatch.setattr(run_production_acceptance, "run_acceptance", fail)

    assert run_production_acceptance.main([]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "[production-acceptance] failed\n"
    assert "private-token-value" not in captured.err
