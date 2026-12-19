"""Frozen RCAEval task export and bounded read-only telemetry contract."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SourcePin(StrictModel):
    repository: Literal["phamquiluan/RCAEval"]
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    index_path: Literal["cases.parquet"]
    index_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    license: Literal["MIT"]


class SplitContract(StrictModel):
    role: Literal["DEVELOPMENT", "HOLDOUT"]
    dataset: Literal["RE2-OB", "RE2-TT"]
    expected_cases: Literal[90]
    candidate_services: tuple[str, ...] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def unique_candidates(self) -> SplitContract:
        if tuple(sorted(self.candidate_services)) != self.candidate_services:
            raise ValueError("candidate services must be sorted")
        if len(set(self.candidate_services)) != len(self.candidate_services):
            raise ValueError("candidate services must be unique")
        return self


class EvaluationBudget(StrictModel):
    max_model_calls_per_case: int = Field(ge=1, le=20)
    max_tool_calls_per_case: int = Field(ge=1, le=100)
    max_input_tokens_per_case: int = Field(ge=1, le=100_000)
    max_output_tokens_per_case: int = Field(ge=1, le=20_000)
    timeout_ms_per_case: int = Field(ge=1_000, le=600_000)


class ScoringContract(StrictModel):
    primary_metrics: tuple[Literal["service_top_1", "service_top_3"], ...]
    missing_prediction_policy: Literal["MISS"]
    invalid_prediction_policy: Literal["MISS"]
    unknown_case_policy: Literal["REJECT_RUN"]
    duplicate_case_policy: Literal["REJECT_RUN"]
    incompatible_label_policy: Literal["REFUSE_EQUIVALENCE"]
    confidence_level: float = Field(ge=0.95, le=0.95, allow_inf_nan=False)
    bootstrap_iterations: int = Field(ge=1_000, le=100_000)
    bootstrap_seed: int = Field(ge=0, le=2**32 - 1)
    minimum_relevant_effect: float = Field(gt=0, le=1)


class FeatureAggregationContract(StrictModel):
    metric_grouping: Literal["NORMALIZED_COLUMN_WITH_SERVICE_REMOVED"]
    standardization: Literal["POPULATION_Z_SCORE_ACROSS_CANDIDATE_SERVICES"]
    aggregation: Literal["EQUAL_MEAN_OF_AVAILABLE_PER_METRIC_SCORES"]
    missing_policy: Literal["OMIT_METRIC_SERVICE_VALUE; ALL_MISSING_IS_NULL"]
    zero_variance_policy: Literal["ALL_OBSERVED_SERVICES_SCORE_ZERO"]
    lower_is_worse_tokens: tuple[Literal["available", "free", "healthy", "idle", "success"], ...]
    tie_policy: Literal["EQUAL_RAW_VALUES_RECEIVE_EQUAL_SCORES"]
    row_aggregation: Literal["COMPLETE_DETERMINISTIC_TIME_BUCKETS"]
    max_aggregate_rows_per_query: Literal[200]
    unknown_service_policy: Literal["EXCLUDE_AND_REPORT"]
    coverage_policy: Literal["REPORT_SOURCE_REPRESENTED_EXCLUDED_BUCKETS_AND_TRUNCATION"]


class RcaEvalProtocol(StrictModel):
    schema_version: Literal["rcaeval-protocol/2.0.0"]
    protocol_id: Literal["agentops-rcaeval-re2-service-localization-v2"]
    source: SourcePin
    splits: tuple[SplitContract, SplitContract]
    budget: EvaluationBudget
    scoring: ScoringContract
    feature_aggregation: FeatureAggregationContract
    controls: tuple[
        Literal[
            "source_hash_preflight",
            "label_free_runtime",
            "read_only_telemetry",
            "oracle_free_time_boundary",
            "per_metric_normalized_anomaly",
            "paired_case_parity",
            "interleaved_arm_order",
        ],
        ...,
    ]

    @model_validator(mode="after")
    def valid_splits_and_controls(self) -> RcaEvalProtocol:
        if [(item.role, item.dataset) for item in self.splits] != [
            ("DEVELOPMENT", "RE2-OB"),
            ("HOLDOUT", "RE2-TT"),
        ]:
            raise ValueError("development and holdout splits are frozen")
        if len(set(self.controls)) != len(self.controls):
            raise ValueError("controls must be unique")
        if self.feature_aggregation.lower_is_worse_tokens != (
            "available",
            "free",
            "healthy",
            "idle",
            "success",
        ):
            raise ValueError("lower-is-worse metric tokens are frozen")
        return self


class Modality(StrEnum):
    METRICS = "metrics"
    LOGS = "logs"
    TRACES = "traces"


class FileBinding(StrictModel):
    modality: Modality
    file_name: str = Field(pattern=r"^(metrics|logs|traces)\.parquet$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    available: bool

    @model_validator(mode="after")
    def modality_matches_file(self) -> FileBinding:
        if self.file_name != f"{self.modality.value}.parquet":
            raise ValueError("modality and file name differ")
        if self.available and (self.size_bytes == 0 or self.sha256 == "0" * 64):
            raise ValueError("available modality requires a non-empty content binding")
        if not self.available and (self.size_bytes != 0 or self.sha256 != "0" * 64):
            raise ValueError("missing modality must use the zero binding")
        return self


class TaskManifest(StrictModel):
    schema_version: Literal["rcaeval-task/2.0.0"]
    protocol_id: Literal["agentops-rcaeval-re2-service-localization-v2"]
    protocol_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    case_id: str = Field(pattern=r"^re2-(ob|tt)-[0-9a-f]{16}$")
    split_role: Literal["DEVELOPMENT", "HOLDOUT"]
    system: Literal["ONLINE_BOUTIQUE", "TRAIN_TICKET"]
    observation_start_unix_s: int = Field(ge=0)
    analysis_split_unix_s: int = Field(ge=0)
    observation_end_unix_s: int = Field(ge=0)
    candidate_services: tuple[str, ...] = Field(min_length=5, max_length=5)
    files: tuple[FileBinding, ...] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def valid_window_and_modalities(self) -> TaskManifest:
        if not (
            self.observation_start_unix_s
            < self.analysis_split_unix_s
            <= self.observation_end_unix_s
        ):
            raise ValueError("analysis split must create non-empty observation windows")
        expected_split = (
            self.observation_start_unix_s
            + (self.observation_end_unix_s - self.observation_start_unix_s + 1) // 2
        )
        if self.analysis_split_unix_s != expected_split:
            raise ValueError("analysis split must be the observation-window midpoint")
        if tuple(sorted(self.candidate_services)) != self.candidate_services:
            raise ValueError("candidate services must be sorted")
        if len(set(self.candidate_services)) != len(self.candidate_services):
            raise ValueError("candidate services must be unique")
        if tuple(item.modality for item in self.files) != tuple(Modality):
            raise ValueError("task files must list metrics, logs, then traces")
        return self


class Answer(StrictModel):
    case_id: str
    source_case: str
    root_cause_service: str
    fault: str


class AnswerSet(StrictModel):
    schema_version: Literal["rcaeval-answers/2.0.0"]
    protocol_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    answers: tuple[Answer, ...]


class TaskIndex(StrictModel):
    schema_version: Literal["rcaeval-task-index/2.0.0"]
    protocol_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_index_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    tasks: tuple[TaskManifest, ...]

    @model_validator(mode="after")
    def unique_cases(self) -> TaskIndex:
        case_ids = tuple(task.case_id for task in self.tasks)
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("task index contains duplicate case IDs")
        return self


class TaskExportValidation(StrictModel):
    schema_version: Literal["rcaeval-task-export-validation/1.0.0"]
    task_count: Literal[180]
    development_count: Literal[90]
    holdout_count: Literal[90]
    available_file_count: int = Field(ge=0, le=540)
    unavailable_file_count: int = Field(ge=0, le=540)
    label_isolation_validated: Literal[True]


class TelemetryQuery(StrictModel):
    modality: Modality
    columns: tuple[str, ...] = Field(min_length=1, max_length=8)
    start_unix_s: int = Field(ge=0)
    end_unix_s: int = Field(ge=0)
    limit: int = Field(ge=1, le=200)

    @model_validator(mode="after")
    def valid_query(self) -> TelemetryQuery:
        if self.end_unix_s < self.start_unix_s:
            raise ValueError("query end precedes start")
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("query columns must be unique")
        return self


class TelemetryResult(StrictModel):
    schema_version: Literal["rcaeval-telemetry-result/2.0.0"]
    case_id: str
    modality: Modality
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    columns: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]
    aggregation: Literal["COMPLETE_DETERMINISTIC_TIME_BUCKETS"]
    source_rows: int = Field(ge=0)
    represented_rows: int = Field(ge=0)
    excluded_rows: int = Field(ge=0)
    time_bucket_count: int = Field(ge=1, le=200)
    populated_time_buckets: int = Field(ge=0, le=200)
    missing_time_buckets: int = Field(ge=0, le=200)
    coverage_ratio: float = Field(ge=0, le=1, allow_inf_nan=False)
    truncated: Literal[False]

    @model_validator(mode="after")
    def valid_coverage(self) -> TelemetryResult:
        if self.represented_rows + self.excluded_rows != self.source_rows:
            raise ValueError("telemetry coverage row counts do not reconcile")
        if self.populated_time_buckets + self.missing_time_buckets != self.time_bucket_count:
            raise ValueError("telemetry bucket counts do not reconcile")
        expected = 1.0 if self.source_rows == 0 else self.represented_rows / self.source_rows
        if not math.isclose(self.coverage_ratio, expected, rel_tol=0, abs_tol=1e-12):
            raise ValueError("telemetry coverage ratio does not reconcile")
        return self


def _canonical_bytes(value: BaseModel) -> bytes:
    return json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def protocol_sha256(protocol: RcaEvalProtocol) -> str:
    return hashlib.sha256(_canonical_bytes(protocol)).hexdigest()


def load_protocol(path: Path = Path("evaluation/rcaeval/v2/protocol.json")) -> RcaEvalProtocol:
    return RcaEvalProtocol.model_validate_json(path.read_bytes())


def validate_task_export(
    *, protocol: RcaEvalProtocol, task_index: TaskIndex, task_root: Path
) -> TaskExportValidation:
    """Validate the complete label-free export before any provider-visible effect."""
    protocol_hash = protocol_sha256(protocol)
    if task_index.protocol_sha256 != protocol_hash:
        raise ValueError("task index protocol binding mismatch")
    if task_index.source_index_sha256 != protocol.source.index_sha256:
        raise ValueError("task index source binding mismatch")
    if len(task_index.tasks) != 180:
        raise ValueError("task export must contain exactly 180 cases")
    if task_root.is_symlink() or not task_root.is_dir():
        raise ValueError("task export root must be a regular directory")
    tasks_root = task_root / "tasks"
    if tasks_root.is_symlink() or not tasks_root.is_dir():
        raise ValueError("task export tasks root must be a regular directory")

    expected_dirs = {task.case_id for task in task_index.tasks}
    actual_entries = {entry.name for entry in tasks_root.iterdir()}
    if actual_entries != expected_dirs:
        raise ValueError("task export directory set differs from the task index")

    split_by_role = {split.role: split for split in protocol.splits}
    expected_system = {"DEVELOPMENT": "ONLINE_BOUTIQUE", "HOLDOUT": "TRAIN_TICKET"}
    expected_prefix = {"DEVELOPMENT": "re2-ob-", "HOLDOUT": "re2-tt-"}
    forbidden_columns = {
        "case",
        "dataset",
        "fault",
        "inject_time",
        "injection_time",
        "root_cause_service",
        "source_case",
    }
    time_column = {
        Modality.METRICS: "time",
        Modality.LOGS: "timestamp",
        Modality.TRACES: "startTimeMillis",
    }
    split_counts = {"DEVELOPMENT": 0, "HOLDOUT": 0}
    available_files = 0
    unavailable_files = 0
    for indexed_task in task_index.tasks:
        split_counts[indexed_task.split_role] += 1
        split = split_by_role[indexed_task.split_role]
        if indexed_task.candidate_services != split.candidate_services:
            raise ValueError("task candidate services differ from the frozen split")
        if indexed_task.system != expected_system[indexed_task.split_role]:
            raise ValueError("task system differs from the frozen split")
        if not indexed_task.case_id.startswith(expected_prefix[indexed_task.split_role]):
            raise ValueError("task case ID differs from the frozen split")

        task_dir = tasks_root / indexed_task.case_id
        if task_dir.is_symlink() or not task_dir.is_dir():
            raise ValueError("task directory must be a regular directory")
        manifest_path = task_dir / "task.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("task manifest must be a regular file")
        runtime_task = TaskManifest.model_validate_json(manifest_path.read_bytes())
        if runtime_task != indexed_task:
            raise ValueError("runtime task manifest differs from the task index")

        expected_files = {"task.json"}
        for binding in indexed_task.files:
            source = task_dir / binding.file_name
            if binding.available:
                expected_files.add(binding.file_name)
                if source.is_symlink() or not source.is_file():
                    raise ValueError("available telemetry must be a regular file")
                if source.stat().st_size != binding.size_bytes:
                    raise ValueError("telemetry file size differs from its binding")
                if _sha256(source) != binding.sha256:
                    raise ValueError("telemetry file hash differs from its binding")
                schema = pq.read_schema(source)
                if time_column[binding.modality] not in schema.names:
                    raise ValueError("telemetry schema is missing its time column")
                if not pa.types.is_integer(schema.field(time_column[binding.modality]).type):
                    raise ValueError("telemetry time column must use integer epoch values")
                if forbidden_columns.intersection(schema.names):
                    raise ValueError("telemetry schema exposes evaluator-only columns")
                available_files += 1
            else:
                if source.exists() or source.is_symlink():
                    raise ValueError("unavailable telemetry file unexpectedly exists")
                unavailable_files += 1
        if {entry.name for entry in task_dir.iterdir()} != expected_files:
            raise ValueError("task directory contains unexpected runtime files")

    if split_counts != {"DEVELOPMENT": 90, "HOLDOUT": 90}:
        raise ValueError("task export does not contain the frozen 90/90 split")
    return TaskExportValidation(
        schema_version="rcaeval-task-export-validation/1.0.0",
        task_count=180,
        development_count=90,
        holdout_count=90,
        available_file_count=available_files,
        unavailable_file_count=unavailable_files,
        label_isolation_validated=True,
    )


def _case_id(dataset: str, source_case: str, revision: str) -> str:
    system = {"RE2-OB": "ob", "RE2-TT": "tt"}[dataset]
    suffix = hashlib.sha256(f"{revision}:{source_case}".encode()).hexdigest()[:16]
    return f"re2-{system}-{suffix}"


def _write_once(path: Path, content: bytes) -> None:
    if path.exists():
        raise FileExistsError(f"export target already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _link_file(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"source telemetry must be a regular file: {source.name}")
    if target.exists():
        raise FileExistsError(f"export target already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.link(source, target)


def export_tasks(
    *,
    protocol: RcaEvalProtocol,
    index_path: Path,
    telemetry_root: Path,
    output_root: Path,
) -> TaskIndex:
    """Export anonymous hard-linked tasks and a separate evaluator-only answer set."""
    if output_root.exists():
        raise FileExistsError(f"export root already exists: {output_root}")
    if _sha256(index_path) != protocol.source.index_sha256:
        raise ValueError("RCAEval index hash does not match the frozen source pin")
    table = pq.read_table(index_path)
    required = {
        "case",
        "dataset",
        "root_cause_service",
        "fault",
        "time_start",
        "time_end",
        "has_logs",
        "has_traces",
    }
    if not required.issubset(table.column_names):
        raise ValueError("RCAEval index is missing required columns")
    protocol_hash = protocol_sha256(protocol)
    tasks: list[TaskManifest] = []
    answers: list[Answer] = []
    for split in protocol.splits:
        subset = table.filter(pc.equal(table["dataset"], split.dataset))
        rows = sorted(subset.select(sorted(required)).to_pylist(), key=lambda row: row["case"])
        if len(rows) != split.expected_cases:
            raise ValueError(f"{split.dataset} case count differs from the frozen contract")
        for row in rows:
            source_case = str(row["case"])
            if "/" in source_case or "\\" in source_case or source_case in {".", ".."}:
                raise ValueError("unsafe source case identifier")
            case_id = _case_id(split.dataset, source_case, protocol.source.revision)
            observation_start = int(row["time_start"])
            observation_end = int(row["time_end"])
            if observation_end <= observation_start:
                raise ValueError("observation window must contain at least two seconds")
            analysis_split = observation_start + (observation_end - observation_start + 1) // 2
            source_dir = telemetry_root / source_case
            task_dir = output_root / "tasks" / case_id
            bindings: list[FileBinding] = []
            availability = {
                Modality.METRICS: True,
                Modality.LOGS: bool(row["has_logs"]),
                Modality.TRACES: bool(row["has_traces"]),
            }
            for modality in Modality:
                file_name = f"{modality.value}.parquet"
                source = source_dir / file_name
                available = availability[modality]
                if available:
                    _link_file(source, task_dir / file_name)
                    bindings.append(
                        FileBinding(
                            modality=modality,
                            file_name=file_name,
                            sha256=_sha256(source),
                            size_bytes=source.stat().st_size,
                            available=True,
                        )
                    )
                else:
                    if source.exists():
                        raise ValueError("index says modality is missing but a source file exists")
                    bindings.append(
                        FileBinding(
                            modality=modality,
                            file_name=file_name,
                            sha256="0" * 64,
                            size_bytes=0,
                            available=False,
                        )
                    )
            task = TaskManifest(
                schema_version="rcaeval-task/2.0.0",
                protocol_id=protocol.protocol_id,
                protocol_sha256=protocol_hash,
                case_id=case_id,
                split_role=split.role,
                system=("ONLINE_BOUTIQUE" if split.dataset == "RE2-OB" else "TRAIN_TICKET"),
                observation_start_unix_s=observation_start,
                analysis_split_unix_s=analysis_split,
                observation_end_unix_s=observation_end,
                candidate_services=split.candidate_services,
                files=tuple(bindings),
            )
            _write_once(task_dir / "task.json", task.model_dump_json(indent=2).encode() + b"\n")
            tasks.append(task)
            answers.append(
                Answer(
                    case_id=case_id,
                    source_case=source_case,
                    root_cause_service=str(row["root_cause_service"]),
                    fault=str(row["fault"]),
                )
            )
    index = TaskIndex(
        schema_version="rcaeval-task-index/2.0.0",
        protocol_sha256=protocol_hash,
        source_index_sha256=protocol.source.index_sha256,
        tasks=tuple(tasks),
    )
    answer_set = AnswerSet(
        schema_version="rcaeval-answers/2.0.0",
        protocol_sha256=protocol_hash,
        answers=tuple(answers),
    )
    _write_once(output_root / "task-index.json", index.model_dump_json(indent=2).encode() + b"\n")
    _write_once(
        output_root / "evaluator_only" / "answers.json",
        answer_set.model_dump_json(indent=2).encode() + b"\n",
    )
    return index


class ReadOnlyTelemetryAdapter:
    """Hash-verifying bounded Parquet reader with no caller-selected paths."""

    def __init__(self, task_dir: Path) -> None:
        self._task_dir = task_dir
        self.task = TaskManifest.model_validate_json((task_dir / "task.json").read_bytes())

    def columns(self, modality: Modality) -> tuple[str, ...]:
        """Return only the bound Parquet schema; never accept a caller-selected path."""
        binding = next(item for item in self.task.files if item.modality is modality)
        if not binding.available:
            return ()
        source = self._task_dir / binding.file_name
        if source.is_symlink() or source.stat().st_size != binding.size_bytes:
            raise ValueError("telemetry file binding is invalid")
        if _sha256(source) != binding.sha256:
            raise ValueError("telemetry file hash does not match the task binding")
        return tuple(pq.read_schema(source).names)

    def _service_for(self, value: object) -> str | None:
        normalized = "".join(character for character in str(value).lower() if character.isalnum())
        matches = [
            service
            for service in self.task.candidate_services
            if "".join(character for character in service.lower() if character.isalnum())
            in normalized
        ]
        return max(matches, key=len) if matches else None

    def _aggregate_rows(
        self,
        *,
        rows: list[dict[str, Any]],
        request: TelemetryQuery,
        schema: pa.Schema,
        time_column: str,
        start_value: int,
        end_value: int,
    ) -> tuple[tuple[dict[str, Any], ...], int, int, int]:
        service_column = next(
            (name for name in ("container_name", "serviceName") if name in request.columns), None
        )
        status_column = next(
            (name for name in ("statusCode", "status") if name in request.columns), None
        )
        numeric_columns = tuple(
            name
            for name in request.columns
            if name not in {service_column, status_column}
            and (
                pa.types.is_integer(schema.field(name).type)
                or pa.types.is_floating(schema.field(name).type)
                or pa.types.is_decimal(schema.field(name).type)
            )
        )
        categorical_columns = tuple(
            name
            for name in request.columns
            if name not in numeric_columns and name not in {service_column, status_column}
        )
        span = end_value - start_value + 1
        resolve_service = lru_cache(maxsize=256)(self._service_for)

        def aggregate(bucket_count: int) -> tuple[dict[tuple[Any, ...], dict[str, Any]], int]:
            groups: dict[tuple[Any, ...], dict[str, Any]] = {}
            excluded = 0
            for row in rows:
                service = (
                    resolve_service(str(row.get(service_column, ""))) if service_column else None
                )
                if service_column and service is None:
                    excluded += 1
                    continue
                status = None
                if status_column is not None:
                    raw_status = str(row.get(status_column, "")).lower()
                    status = (
                        "ERROR"
                        if "error" in raw_status or raw_status in {"2", "500", "503"}
                        else "OK"
                    )
                timestamp = int(row[time_column])
                bucket = min(bucket_count - 1, (timestamp - start_value) * bucket_count // span)
                categories = (
                    tuple(str(row.get(name, "")) for name in categorical_columns)
                    if categorical_columns
                    else ()
                )
                key = (bucket, service, status, *categories)
                group = groups.get(key)
                if group is None:
                    group = {"count": 0, "values": {name: [] for name in numeric_columns}}
                    groups[key] = group
                    # Group count cannot decrease. Discard this resolution immediately;
                    # the next pass starts from row zero and must represent the entire input.
                    if len(groups) > request.limit:
                        return groups, excluded
                group["count"] += 1
                for name in numeric_columns:
                    value = row.get(name)
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        continue
                    number = float(value)
                    if math.isfinite(number):
                        group["values"][name].append(number)
            return groups, excluded

        bucket_count = request.limit
        groups, excluded_rows = aggregate(bucket_count)
        while len(groups) > request.limit and bucket_count > 1:
            bucket_count = max(1, bucket_count // 2)
            groups, excluded_rows = aggregate(bucket_count)
        if len(groups) > request.limit:
            raise ValueError("telemetry categorical cardinality exceeds the bounded aggregate")

        output: list[dict[str, Any]] = []
        populated: set[int] = set()
        for key in sorted(
            groups, key=lambda item: tuple("" if value is None else str(value) for value in item)
        ):
            bucket, service, status, *categories = key
            populated.add(bucket)
            group = groups[key]
            item: dict[str, Any] = {
                time_column: start_value + bucket * span // bucket_count,
                "__row_count": group["count"],
            }
            if service_column is not None:
                item[service_column] = service
            if status_column is not None:
                item[status_column] = status
            item.update(dict(zip(categorical_columns, categories, strict=True)))
            for name in numeric_columns:
                values = sorted(group["values"][name])
                count = len(values)
                item[name] = None if count == 0 else math.fsum(values) / count
                item[f"__value_count__{name}"] = count
            output.append(item)
        return tuple(output), excluded_rows, bucket_count, len(populated)

    def query(self, request: TelemetryQuery) -> TelemetryResult:
        if not (
            self.task.observation_start_unix_s
            <= request.start_unix_s
            <= request.end_unix_s
            <= self.task.observation_end_unix_s
        ):
            raise ValueError("query window is outside the task observation window")
        binding = next(item for item in self.task.files if item.modality is request.modality)
        if not binding.available:
            raise ValueError(f"{request.modality.value} modality is unavailable")
        source = self._task_dir / binding.file_name
        if source.is_symlink() or source.stat().st_size != binding.size_bytes:
            raise ValueError("telemetry file binding is invalid")
        if _sha256(source) != binding.sha256:
            raise ValueError("telemetry file hash does not match the task binding")
        schema = pq.read_schema(source)
        if request.modality is Modality.TRACES:
            time_column = "startTimeMillis"
            start_value = request.start_unix_s * 1_000
            end_value = request.end_unix_s * 1_000 + 999
        elif request.modality is Modality.LOGS:
            time_column = "timestamp"
            start_value = request.start_unix_s
            end_value = request.end_unix_s
        else:
            time_column = "time"
            start_value = request.start_unix_s
            end_value = request.end_unix_s
        selected = (time_column, *request.columns)
        if len(set(selected)) != len(selected) or any(
            name not in schema.names for name in selected
        ):
            raise ValueError("query requests an unknown or duplicate time column")
        table = pq.read_table(source, columns=list(selected))
        time_values = table[time_column]
        mask = pc.and_(
            pc.greater_equal(time_values, pa.scalar(start_value)),
            pc.less_equal(time_values, pa.scalar(end_value)),
        )
        filtered = table.filter(mask)
        source_rows = filtered.num_rows
        rows, excluded_rows, bucket_count, populated_buckets = self._aggregate_rows(
            rows=filtered.to_pylist(),
            request=request,
            schema=schema,
            time_column=time_column,
            start_value=start_value,
            end_value=end_value,
        )
        represented_rows = source_rows - excluded_rows
        return TelemetryResult(
            schema_version="rcaeval-telemetry-result/2.0.0",
            case_id=self.task.case_id,
            modality=request.modality,
            source_sha256=binding.sha256,
            columns=selected,
            rows=rows,
            aggregation="COMPLETE_DETERMINISTIC_TIME_BUCKETS",
            source_rows=source_rows,
            represented_rows=represented_rows,
            excluded_rows=excluded_rows,
            time_bucket_count=bucket_count,
            populated_time_buckets=populated_buckets,
            missing_time_buckets=bucket_count - populated_buckets,
            coverage_ratio=1.0 if source_rows == 0 else represented_rows / source_rows,
            truncated=False,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--telemetry-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    export_tasks(
        protocol=load_protocol(args.protocol),
        index_path=args.index,
        telemetry_root=args.telemetry_root,
        output_root=args.output_root,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
