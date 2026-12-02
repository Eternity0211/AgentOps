"""The verification record is derived from a complete, content-free transcript."""

import hashlib
import json
import sys
from pathlib import Path

import pytest
from scripts import record_production_verification as record
from scripts.record_production_verification import _PASS, _STAGES, _VERSION_KEYS, summarize

_REVISION = "a" * 40
_VERSIONS = json.dumps(dict.fromkeys(_VERSION_KEYS, "1.2.3")).encode()
_OUTPUT = (
    "\n".join(
        (
            _REVISION,
            "  1 passed (9.8s)",
            *(f"[production-acceptance] stage={stage}" for stage in _STAGES[:-1]),
            _PASS,
            "[production-acceptance] stage=cleanup",
            "cleanup_verified=1",
        )
    )
    + "\n"
).encode()


def test_summary_binds_revision_environment_and_observations() -> None:
    summary = summarize(_OUTPUT, _VERSIONS, _REVISION)
    assert summary["tested_revision"] == _REVISION
    assert summary["acceptance_output_sha256"] == hashlib.sha256(_OUTPUT).hexdigest()
    assert summary["versions_sha256"] == hashlib.sha256(_VERSIONS).hexdigest()
    assert summary["result"]["forbidden"] == 1
    assert summary["result"]["cleanup_verified"] is True


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"[production-acceptance] stage=build-console\n", b""),
        (b"cleanup_verified=1", b"cleanup_verified=0"),
        (b"forbidden=1", b"forbidden=0"),
        (b"  1 passed", b"unexpected raw output\n  1 passed"),
        (_REVISION.encode(), b"b" * 40),
    ],
)
def test_summary_refuses_incomplete_or_unsanitized_runs(old: bytes, new: bytes) -> None:
    with pytest.raises(ValueError, match="successful sanitized acceptance"):
        summarize(_OUTPUT.replace(old, new), _VERSIONS, _REVISION)


def test_summary_refuses_missing_runtime_versions() -> None:
    with pytest.raises(ValueError, match="runtime versions"):
        summarize(_OUTPUT, b"{}", _REVISION)


@pytest.mark.parametrize("head, status", [("b" * 40, ""), (_REVISION, " M source.py")])
def test_write_refuses_mismatched_or_dirty_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: str, status: str
) -> None:
    monkeypatch.setattr(sys, "argv", ["record", "--write", _REVISION, str(tmp_path)])
    monkeypatch.setattr(
        record, "_git", lambda _, command, *args: head if command == "rev-parse" else status
    )
    with pytest.raises(SystemExit, match="2"):
        record.main()
    assert not (tmp_path / "summary.json").exists()


def test_write_refuses_overwrite_and_validation_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "acceptance.txt").write_bytes(_OUTPUT)
    (tmp_path / "versions.json").write_bytes(_VERSIONS)
    results = {"rev-parse": _REVISION, "status": "", "cat-file": "commit"}
    monkeypatch.setattr(record, "_git", lambda _, command, *args: results[command])
    monkeypatch.setattr(sys, "argv", ["record", "--write", _REVISION, str(tmp_path)])
    record.main()
    with pytest.raises(FileExistsError):
        record.main()
    monkeypatch.setattr(sys, "argv", ["record", _REVISION, str(tmp_path)])
    record.main()
    (tmp_path / "summary.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        record.main()
