from __future__ import annotations

import hashlib
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from evaluation.rcaeval_contract import (
    FileBinding,
    Modality,
    ReadOnlyTelemetryAdapter,
    TaskManifest,
    TelemetryQuery,
)
from evaluation.rcaeval_features import (
    FeatureArm,
    _aggregate_metric_scores,
    _standardized_metric,
    build_localization_context,
)

SERVICES = ("alpha", "bravo", "charlie", "delta", "echo")


def _write(path: Path, values: dict[str, list[object]]) -> FileBinding:
    pq.write_table(pa.table(values), path)
    return FileBinding(
        modality=Modality(path.stem),
        file_name=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        size_bytes=path.stat().st_size,
        available=True,
    )


def task_dir(tmp_path: Path) -> Path:
    root = tmp_path / "task"
    root.mkdir()
    metrics: dict[str, list[object]] = {"time": [100, 105, 110, 115]}
    for service in SERVICES:
        metrics[f"{service}_cpu"] = [1.0, 1.0, 1.0, 9.0] if service == "charlie" else [1.0] * 4
    bindings = (
        _write(root / "metrics.parquet", metrics),
        _write(
            root / "logs.parquet",
            {
                "timestamp": [105, 115, 116, 117],
                "container_name": ["alpha", "charlie", "charlie", "outside-scope"],
            },
        ),
        _write(
            root / "traces.parquet",
            {
                "startTimeMillis": [105_000, 115_000, 116_000],
                "serviceName": ["alpha", "charlie", "charlie"],
                "duration": [1.0, 20.0, 22.0],
                "statusCode": ["OK", "ERROR", "ERROR"],
            },
        ),
    )
    task = TaskManifest(
        schema_version="rcaeval-task/2.0.0",
        protocol_id="agentops-rcaeval-re2-service-localization-v2",
        protocol_sha256="1" * 64,
        case_id="re2-ob-0123456789abcdef",
        split_role="HOLDOUT",
        system="ONLINE_BOUTIQUE",
        observation_start_unix_s=100,
        analysis_split_unix_s=110,
        observation_end_unix_s=120,
        candidate_services=SERVICES,
        files=bindings,
    )
    (root / "task.json").write_text(task.model_dump_json(indent=2), "utf-8")
    return root


def test_candidate_adds_label_free_before_after_features_within_budget(tmp_path: Path) -> None:
    root = task_dir(tmp_path)
    baseline = build_localization_context(root, FeatureArm.BASELINE)
    candidate = build_localization_context(root, FeatureArm.CANDIDATE)
    baseline_charlie = next(item for item in baseline.features if item.service == "charlie")
    candidate_charlie = next(item for item in candidate.features if item.service == "charlie")

    assert baseline_charlie.metric_change_anomaly_score is None
    assert baseline_charlie.error_delta is None
    assert candidate_charlie.metric_after_anomaly_score == 2.0
    assert candidate_charlie.metric_change_anomaly_score == 2.0
    assert candidate_charlie.log_delta == 2
    assert candidate_charlie.error_delta == 2
    assert candidate_charlie.duration_delta is None
    assert candidate.tool_calls == baseline.tool_calls == 14
    assert candidate.tool_calls <= 24
    assert len(candidate.coverage_audits) == candidate.tool_calls
    assert all(not audit.truncated for audit in candidate.coverage_audits)
    assert all(
        audit.source_rows == audit.represented_rows + audit.excluded_rows
        for audit in candidate.coverage_audits
    )
    assert sum(audit.excluded_rows for audit in candidate.coverage_audits) == 1
    assert "root_cause" not in candidate.model_dump_json()


def test_metric_standardization_freezes_missing_zero_variance_direction_and_ties() -> None:
    assert _standardized_metric({}, lower_is_worse=False) == {}
    assert _standardized_metric({"alpha": 7.0, "bravo": 7.0}, lower_is_worse=False) == {
        "alpha": 0.0,
        "bravo": 0.0,
    }
    higher = _standardized_metric(
        {"alpha": 1.0, "bravo": 3.0, "charlie": 3.0}, lower_is_worse=False
    )
    lower = _standardized_metric({"alpha": 1.0, "bravo": 3.0, "charlie": 3.0}, lower_is_worse=True)
    assert higher["bravo"] == higher["charlie"]
    assert lower == {service: -score for service, score in higher.items()}


def test_metric_aggregation_is_invariant_to_units_and_omits_missing_values() -> None:
    candidates = ("alpha", "bravo", "charlie")
    scores = _aggregate_metric_scores(
        {
            "alpha": {"cpu": 1.0, "memory": 1_000_000.0},
            "bravo": {"cpu": 1.0, "memory": 1_000_000.0},
            "charlie": {"cpu": 9.0, "memory": 9_000_000.0},
        },
        candidates,
    )
    assert scores["charlie"] is not None and scores["charlie"] > 1.0
    missing = _aggregate_metric_scores({"alpha": {"cpu": 1.0}}, candidates)
    assert missing == {"alpha": 0.0, "bravo": None, "charlie": None}


def test_feature_builder_refuses_tampered_bound_telemetry(tmp_path: Path) -> None:
    root = task_dir(tmp_path)
    (root / "metrics.parquet").write_bytes(b"tampered")
    try:
        build_localization_context(root, FeatureArm.CANDIDATE)
    except ValueError as error:
        assert "binding" in str(error) or "hash" in str(error)
    else:  # pragma: no cover
        raise AssertionError("tampered telemetry was accepted")


def test_overfull_bucket_pass_restarts_and_keeps_late_rows(tmp_path: Path) -> None:
    root = task_dir(tmp_path)
    manifest = root / "task.json"
    task = TaskManifest.model_validate_json(manifest.read_bytes())
    timestamps = [100, 100, 106, 106, 112, 112, 119, 119, 120]
    services = ["alpha", "bravo"] * 4 + ["outside"]
    for _ in range(2):
        binding = _write(
            root / "logs.parquet", {"timestamp": list(timestamps), "container_name": list(services)}
        )
        updated = task.model_copy(update={"files": (task.files[0], binding, task.files[2])})
        manifest.write_text(updated.model_dump_json(), "utf-8")
        result = ReadOnlyTelemetryAdapter(root).query(
            TelemetryQuery(
                modality=Modality.LOGS,
                columns=("container_name",),
                start_unix_s=100,
                end_unix_s=120,
                limit=4,
            )
        )
        assert (result.source_rows, result.represented_rows, result.excluded_rows) == (9, 8, 1)
        assert result.time_bucket_count == result.populated_time_buckets == 2
        assert [
            (row["timestamp"], row["container_name"], row["__row_count"]) for row in result.rows
        ] == [(100, "alpha", 2), (100, "bravo", 2), (110, "alpha", 2), (110, "bravo", 2)]
        timestamps.reverse()
        services.reverse()
