from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
from evaluation.fetch_rcaeval import Receipt
from evaluation.rcaeval_confirmation_preflight import Blocker, PreflightReport, Status, audit
from evaluation.rcaeval_contract import (
    Modality,
    SourcePin,
    TaskIndex,
    load_protocol,
    protocol_sha256,
)
from evaluation.run_rcaeval_pair import RcaEvalRunPlan, verify_frozen_sources


def test_preflight_reports_every_missing_external_prerequisite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    report = audit(
        protocol_path=Path("evaluation/rcaeval/v2/protocol.json"),
        source_index=tmp_path / "cases.parquet",
        telemetry_root=tmp_path / "telemetry",
        task_export=tmp_path / "export",
    )
    assert report.status is Status.BLOCKED
    assert report.blockers == (
        Blocker.SOURCE_INDEX_MISSING,
        Blocker.TELEMETRY_ROOT_MISSING,
        Blocker.TASK_EXPORT_MISSING,
        Blocker.PROVIDER_CREDENTIAL_MISSING,
    )
    assert report.old_confirmation_outcomes_touched is False
    assert report.task_export_label_isolation_validated is None


def test_preflight_rejects_source_hash_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "present-but-not-recorded")
    index = tmp_path / "cases.parquet"
    index.write_bytes(b"wrong")
    (tmp_path / "telemetry").mkdir()
    report = audit(
        protocol_path=Path("evaluation/rcaeval/v2/protocol.json"),
        source_index=index,
        telemetry_root=tmp_path / "telemetry",
        task_export=tmp_path / "export",
    )
    assert Blocker.SOURCE_INDEX_HASH_MISMATCH in report.blockers
    assert report.source_index_hash_matches is False


def test_protocol_pin_cannot_be_replaced_by_a_same_size_file() -> None:
    protocol = load_protocol()
    replacement = b"0" * 31_157
    assert hashlib.sha256(replacement).hexdigest() != protocol.source.index_sha256
    assert protocol.source == SourcePin(
        repository="phamquiluan/RCAEval",
        revision="8b6c06a7a15bcecdbf70b611a13b789c5925dc17",
        index_path="cases.parquet",
        index_sha256="ec0008c90d0c97076bc98370ac824c3c5a49be95d00bd6d6044ea8061861d271",
        license="MIT",
    )


def test_preflight_rejects_malformed_export_with_failed_label_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "present-but-not-recorded")
    export = tmp_path / "export"
    export.mkdir()
    export.joinpath("task-index.json").write_text("{}", "utf-8")

    report = audit(
        protocol_path=Path("evaluation/rcaeval/v2/protocol.json"),
        source_index=tmp_path / "cases.parquet",
        telemetry_root=tmp_path / "telemetry",
        task_export=export,
    )

    assert Blocker.TASK_EXPORT_INVALID in report.blockers
    assert report.task_export_label_isolation_validated is False


def test_published_preflight_is_fail_closed_and_does_not_touch_old_outcomes() -> None:
    report = json.loads(Path("evaluation/results/rcaeval/v1/preflight-001.json").read_text("utf-8"))
    assert report["status"] == "BLOCKED"
    assert report["blockers"] == [
        "SOURCE_INDEX_MISSING",
        "TELEMETRY_ROOT_MISSING",
        "TASK_EXPORT_MISSING",
    ]
    assert report["provider_credential_present"] is True
    assert report["old_confirmation_outcomes_touched"] is False


def test_pinned_export_matches_download_and_offline_preflight() -> None:
    results = Path("evaluation/results/rcaeval/v2")
    receipt = Receipt.model_validate_json((results / "download-receipt.json").read_bytes())
    report = PreflightReport.model_validate_json((results / "preflight-001.json").read_bytes())
    raw = Path("evaluation/rcaeval/v2/task-index.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "23f3bf92017c7c1d5a5aeee61dd602832c8fe56c0505b3a0373ec5e24f554d5a"
    )
    index = TaskIndex.model_validate_json(raw)
    protocol = load_protocol()
    assert receipt.revision == report.source_revision == protocol.source.revision
    assert receipt.index_sha256 == index.source_index_sha256 == protocol.source.index_sha256
    assert report.protocol_sha256 == index.protocol_sha256 == protocol_sha256(protocol)
    assert report.source_index_hash_matches and report.task_export_label_isolation_validated
    assert report.blockers == (Blocker.PROVIDER_CREDENTIAL_MISSING,)
    assert report.status is Status.BLOCKED and not report.provider_credential_present
    assert len(index.tasks) == receipt.cases == report.task_export_case_count == 180
    assert Counter(t.split_role for t in index.tasks) == {"DEVELOPMENT": 90, "HOLDOUT": 90}
    for task in index.tasks:
        split = next(s for s in protocol.splits if s.role == task.split_role)
        assert task.candidate_services == split.candidate_services
        assert task.protocol_sha256 == index.protocol_sha256
    available = [f for t in index.tasks for f in t.files if f.available]
    missing = [(t.split_role, f.modality) for t in index.tasks for f in t.files if not f.available]
    assert missing == [("HOLDOUT", Modality.LOGS)]
    assert report.task_export_unavailable_file_count == 1
    assert (
        len(available) == receipt.verified_files == report.task_export_available_file_count == 539
    )
    assert sum(f.size_bytes for f in available) == receipt.telemetry_bytes == 2888230929


def test_published_plan_matches_ready_export_and_frozen_implementation() -> None:
    base = Path("evaluation/rcaeval/v2")
    raw = (base / "plan.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "cb4df0ab16bf822438cb6310dc2437fbb5c9848f9d5f679c1d9a69ea1df5c4cb"
    )
    plan = RcaEvalRunPlan.model_validate_json(raw)
    ready = PreflightReport.model_validate_json(
        Path("evaluation/results/rcaeval/v2/preflight-002.json").read_bytes()
    )
    assert ready.status is Status.READY and ready.provider_credential_present
    assert not ready.blockers and ready.task_export_label_isolation_validated
    assert plan.protocol_sha256 == ready.protocol_sha256 == protocol_sha256(load_protocol())
    assert (
        plan.task_index_sha256
        == hashlib.sha256((base / "task-index.json").read_bytes()).hexdigest()
    )
    assert plan.export_audit.task_count == ready.task_export_case_count
    assert plan.export_audit.available_file_count == ready.task_export_available_file_count
    assert plan.export_audit.unavailable_file_count == ready.task_export_unavailable_file_count
    assert plan.expected_cases == 90 and plan.budget == load_protocol().budget
    assert plan.resource_ceilings.maximum_candidate_failures == 0
    verify_frozen_sources(Path.cwd(), plan)
