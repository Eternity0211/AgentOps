"""Development pair lifecycle and local binding checks."""

import json
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from evaluation import run_memory_development as runner


@pytest.mark.parametrize(
    "address", ["127.0.0.1:8080", "127.0.0.1:18080", "0.0.0.0:8080", "127.0.0.1:9000"]
)
def test_binding(address: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(stdout=address)))
    if address in {"127.0.0.1:8080", "127.0.0.1:18080"}:
        assert runner._gateway() == "http://" + address
    else:
        with pytest.raises(RuntimeError):
            runner._gateway()


@pytest.mark.parametrize("failure", ["none", "probe", "cleanup", "restore"])
def test_lifecycle(failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "_gateway", Mock(return_value="http://127.0.0.1:8080"))
    monkeypatch.setattr(httpx.Client, "get", Mock())
    monkeypatch.setattr(
        runner,
        "deployment_observation",
        Mock(side_effect=[{"version": "1.0.0"}, {"version": "2.0.0"}, {"version": "1.0.0"}]),
    )
    monkeypatch.setattr(runner, "wait_target", Mock())
    inject = Mock(return_value=0)
    clean = Mock(return_value=int(failure == "cleanup"))
    monkeypatch.setattr(runner, "inject", inject)
    monkeypatch.setattr(runner, "clean", clean)
    monkeypatch.setattr(
        runner, "_checkout", Mock(return_value=500 if failure == "restore" else 200)
    )
    refused = {"outcome": "FAIL"}
    monkeypatch.setattr(
        runner,
        "_probe",
        Mock(side_effect=[refused, RuntimeError("probe") if failure == "probe" else refused]),
    )
    root = tmp_path / "run"
    if failure == "none":
        report = runner.capture(root)
        assert report["fault"] == report["control"] == refused
        assert report["after_cleanup"] == 200
    else:
        with pytest.raises(RuntimeError):
            runner.capture(root)
        assert json.loads((root / "summary.json").read_bytes())["failure"] == "RuntimeError"
    clean.assert_called_once_with(**inject.call_args.kwargs)
    with pytest.raises(FileExistsError):
        monkeypatch.setattr(
            runner, "deployment_observation", Mock(return_value={"version": "1.0.0"})
        )
        runner.capture(root)
    inject.assert_called_once()


def test_failed_probe_preserves_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import AsyncMock

    start = datetime(2026, 12, 20, tzinfo=UTC)
    clock = Mock()
    clock.now.return_value = start

    def advance(seconds: int) -> None:
        clock.now.return_value += timedelta(seconds=seconds)

    monkeypatch.setattr(runner, "datetime", clock)
    monkeypatch.setattr(time, "sleep", advance)
    monkeypatch.setattr(runner, "_checkout", Mock(return_value=200))
    monkeypatch.setattr(
        runner, "collect_memory_evidence", AsyncMock(side_effect=RuntimeError("read"))
    )
    with httpx.Client() as client, pytest.raises(RuntimeError, match="read"):
        runner._probe(tmp_path, client)
    data = json.loads(next(tmp_path.glob("*/window.json")).read_bytes())
    assert clock.now.return_value - datetime.fromisoformat(data["end"]) == timedelta(seconds=30)
    assert data["statuses"] == [200] * 6
    assert datetime.fromisoformat(data["end"]) - datetime.fromisoformat(data["start"]) >= timedelta(
        seconds=1
    )
