"""The production acceptance runner remains cross-platform and credential-safe."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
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
    def fail(*, skip_build: bool, worker_resume: bool, enabled_worker: bool) -> None:
        assert not skip_build
        assert not worker_resume
        assert not enabled_worker
        raise AcceptanceFailure("private-token-value")

    monkeypatch.setattr(run_production_acceptance, "run_acceptance", fail)

    assert run_production_acceptance.main([]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "[production-acceptance] failed\n"
    assert "private-token-value" not in captured.err


@pytest.mark.parametrize(
    ("crash_exit", "first_state", "last_state", "failure"),
    [
        (75, "LEASED|1", "COMPLETED|2", None),
        (1, "LEASED|1", "COMPLETED|2", "crash mode"),
        (75, "PENDING|0", "COMPLETED|2", "recoverable lease"),
        (75, "LEASED|1", "COMPLETED|1", "reclaimed lease"),
    ],
)
def test_worker_acceptance_requires_abrupt_exit_and_exact_lease_attempts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    crash_exit: int,
    first_state: str,
    last_state: str,
    failure: str | None,
) -> None:
    responses = iter(((0, ""), (crash_exit, ""), (0, first_state), (0, ""), (0, last_state)))

    def run(arguments: Sequence[str], **options: object) -> subprocess.CompletedProcess[str]:
        assert arguments[:2] == ("docker", "compose")
        assert options["capture_output"] is True
        return_code, output = next(responses)
        return subprocess.CompletedProcess(arguments, return_code, output, "private detail")

    monkeypatch.setattr("scripts.run_production_acceptance.subprocess.run", run)
    if failure is None:
        run_production_acceptance._verify_worker_resume(("docker", "compose"), tmp_path)
        assert "takeover=1" in capsys.readouterr().out
    else:
        with pytest.raises(AcceptanceFailure, match=failure):
            run_production_acceptance._verify_worker_resume(("docker", "compose"), tmp_path)
        assert capsys.readouterr().out == ""
