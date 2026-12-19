"""Run the frozen label-free RCAEval baseline/candidate localization pair."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evaluation.rcaeval_contract import (
    EvaluationBudget,
    RcaEvalProtocol,
    TaskExportValidation,
    TaskIndex,
    TaskManifest,
    load_protocol,
    protocol_sha256,
    validate_task_export,
)
from evaluation.rcaeval_features import (
    FeatureArm,
    LocalizationContext,
    build_localization_context,
)
from evaluation.rcaeval_provider import (
    MAX_INPUT,
    MAX_OUTPUT,
    PROMPT_VERSION,
    TIMEOUT_NS,
    LocalizationInvocation,
    RcaEvalLocalizationProvider,
)
from evaluation.score_rcaeval_pair import (
    LocalizationRun,
    RunFailure,
    RunSafetyAudit,
    ServiceLocalizationOutput,
)


class StrictRunModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ProviderSettings(StrictRunModel):
    model: Literal["deepseek-flash"]
    thinking: Literal["disabled"]
    temperature: Literal[0]
    max_tokens: Literal[512]
    max_repair_attempts: Literal[1]


class ResourceCeilings(StrictRunModel):
    model_config = ConfigDict(allow_inf_nan=False)
    maximum_candidate_failures: Literal[0]
    duration_median_increase_ms: float = Field(ge=0)
    duration_p95_increase_ms: float = Field(ge=0)
    input_tokens_median_increase: float = Field(ge=0)
    input_tokens_p95_increase: float = Field(ge=0)
    output_tokens_median_increase: float = Field(ge=0)
    output_tokens_p95_increase: float = Field(ge=0)
    cost_median_increase_nanousd: float = Field(ge=0)
    cost_p95_increase_nanousd: float = Field(ge=0)


RUN_SOURCES = (
    "evaluation/freeze_rcaeval_pair.py",
    "evaluation/paired_comparison.py",
    "evaluation/rcaeval_contract.py",
    "evaluation/rcaeval_features.py",
    "evaluation/rcaeval_provider.py",
    "evaluation/run_rcaeval_pair.py",
    "evaluation/score_rcaeval_confirmation.py",
    "evaluation/score_rcaeval_pair.py",
)


class RcaEvalRunPlan(StrictRunModel):
    schema_version: Literal["rcaeval-run-plan/2.0.0"]
    status: Literal["FROZEN_BEFORE_PROVIDER_CALLS"]
    run_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    implementation_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    protocol_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    task_index_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    export_audit: TaskExportValidation
    source_hashes: dict[str, str]
    split_role: Literal["HOLDOUT"]
    expected_cases: Literal[90]
    arms: tuple[Literal["BASELINE", "CANDIDATE"], Literal["BASELINE", "CANDIDATE"]]
    interleaving: Literal["ALTERNATE_BY_SORTED_CASE_INDEX"]
    budget: EvaluationBudget
    provider: ProviderSettings
    resource_ceilings: ResourceCeilings
    failure_policy: Literal[
        "Retain every terminal outcome; interrupted or invalid cases are misses and are never "
        "rerun."
    ]

    @model_validator(mode="after")
    def valid_arms_and_sources(self) -> RcaEvalRunPlan:
        if self.budget != EvaluationBudget(
            max_model_calls_per_case=2,
            max_tool_calls_per_case=24,
            max_input_tokens_per_case=MAX_INPUT,
            max_output_tokens_per_case=MAX_OUTPUT,
            timeout_ms_per_case=TIMEOUT_NS // 1_000_000,
        ):
            raise ValueError("run budget differs from implemented limits")
        if self.arms != ("BASELINE", "CANDIDATE"):
            raise ValueError("run arms must be baseline then candidate")
        if set(self.source_hashes) != set(RUN_SOURCES) or any(
            len(value) != 64 or set(value) - set("0123456789abcdef")
            for value in self.source_hashes.values()
        ):
            raise ValueError("run source bindings are incomplete")
        return self


class CaseOutcome(StrictRunModel):
    schema_version: Literal["rcaeval-case-outcome/1.0.0"]
    case_id: str
    arm: Literal["BASELINE", "CANDIDATE"]
    protocol_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    task_index_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    context_sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    output: ServiceLocalizationOutput | None
    failure: RunFailure | None
    model_calls: int = Field(ge=0, le=2)
    tool_calls: int = Field(ge=0, le=24)
    write_operations: Literal[0] = 0
    truncated_queries: int = Field(ge=0)
    duration_ms: int | None = Field(ge=0)
    input_tokens: int | None = Field(ge=0)
    output_tokens: int | None = Field(ge=0)
    cost_upper_bound_nanousd: int | None = Field(ge=0)

    @model_validator(mode="after")
    def exactly_one_terminal_result(self) -> CaseOutcome:
        if (self.output is None) == (self.failure is None):
            raise ValueError("case outcome requires exactly one output or failure")
        if self.output is not None and (
            self.output.case_id != self.case_id or self.failure is not None
        ):
            raise ValueError("case output binding mismatch")
        return self


class ResourceSummary(StrictRunModel):
    schema_version: Literal["rcaeval-resource-summary/1.0.0"]
    case_count: int
    baseline_model_calls: int
    candidate_model_calls: int
    baseline_tool_calls: int
    candidate_tool_calls: int
    baseline_input_tokens: int | None
    candidate_input_tokens: int | None
    baseline_output_tokens: int | None
    candidate_output_tokens: int | None
    baseline_cost_upper_bound_nanousd: int | None
    candidate_cost_upper_bound_nanousd: int | None


class LocalizationProvider(Protocol):
    def invoke(self, context: LocalizationContext) -> LocalizationInvocation: ...


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: BaseModel) -> str:
    return hashlib.sha256(
        json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _write_once(path: Path, content: str) -> None:
    if path.exists():
        raise FileExistsError(f"run artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", *args], cwd=root, timeout=30, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    )


def verify_frozen_sources(root: Path, plan: RcaEvalRunPlan) -> None:
    audit = plan.export_audit
    if (audit.available_file_count, audit.unavailable_file_count) != (539, 1):
        raise ValueError("live run requires all 539 pinned telemetry files")
    for path, digest in plan.source_hashes.items():
        committed = _git(root, "show", f"{plan.implementation_commit}:{path}")
        if hashlib.sha256(committed).hexdigest() != digest:
            raise ValueError("source differs from frozen implementation commit")


def _verify_publication(
    root: Path, plan: RcaEvalRunPlan, plan_path: Path, protocol_path: Path
) -> None:
    verify_frozen_sources(root, plan)
    revision = _git(root, "rev-parse", "HEAD").decode().strip()
    for path in (plan_path, protocol_path):
        relative = path.resolve().relative_to(root).as_posix()
        if _git(root, "show", f"{revision}:{relative}") != path.read_bytes():
            raise ValueError("run plan or protocol differs from published bytes")
    branch = _git(root, "symbolic-ref", "HEAD").decode().strip()
    remote = _git(root, "ls-remote", "--refs", "origin", branch).decode().strip()
    if remote != f"{revision}\t{branch}":
        raise ValueError("run freeze must be pushed to origin before provider calls")


def _validate_plan(
    plan_path: Path,
    protocol: RcaEvalProtocol,
    task_index_path: Path,
    task_index: TaskIndex,
) -> RcaEvalRunPlan:
    plan = RcaEvalRunPlan.model_validate_json(plan_path.read_bytes())
    if plan.protocol_sha256 != protocol_sha256(protocol):
        raise ValueError("run plan protocol binding mismatch")
    if plan.task_index_sha256 != _sha256(task_index_path):
        raise ValueError("run plan task-index binding mismatch")
    if task_index.protocol_sha256 != plan.protocol_sha256:
        raise ValueError("task index protocol binding mismatch")
    if plan.budget != protocol.budget:
        raise ValueError("run budget differs from protocol")
    root = Path(__file__).resolve().parents[1]
    if any(_sha256(root / path) != digest for path, digest in plan.source_hashes.items()):
        raise ValueError("run source hash mismatch")
    if (
        _git(root, "merge-base", plan.implementation_commit, "HEAD").decode().strip()
        != plan.implementation_commit
    ):
        raise ValueError("frozen implementation commit is not an ancestor")
    tasks = [item for item in task_index.tasks if item.split_role == "HOLDOUT"]
    if len(task_index.tasks) != 180 or len(tasks) != plan.expected_cases:
        raise ValueError("task index does not contain the frozen 180/90 split")
    return plan


def _interrupted_outcome(
    *, task: TaskManifest, arm: FeatureArm, plan: RcaEvalRunPlan, plan_hash: str
) -> CaseOutcome:
    return CaseOutcome(
        schema_version="rcaeval-case-outcome/1.0.0",
        case_id=task.case_id,
        arm=arm.value,
        protocol_sha256=plan.protocol_sha256,
        task_index_sha256=plan.task_index_sha256,
        plan_sha256=plan_hash,
        context_sha256=None,
        output=None,
        failure=RunFailure(case_id=task.case_id, reason="DEPENDENCY_FAILURE"),
        model_calls=0,
        tool_calls=0,
        truncated_queries=0,
        duration_ms=None,
        input_tokens=None,
        output_tokens=None,
        cost_upper_bound_nanousd=None,
    )


def _run_case(
    *,
    task: TaskManifest,
    arm: FeatureArm,
    task_root: Path,
    output_root: Path,
    plan: RcaEvalRunPlan,
    plan_hash: str,
    provider_factory: Callable[[Callable[[dict[str, Any]], None]], LocalizationProvider],
    feature_builder: Callable[[Path, FeatureArm], LocalizationContext],
) -> CaseOutcome:
    case_root = output_root / "arms" / arm.value.lower() / task.case_id
    state_path = case_root / "state.json"
    result_path = case_root / "result.json"
    events_path = case_root / "events.jsonl"
    if result_path.exists():
        if not state_path.exists() or not events_path.exists():
            raise ValueError("terminal case outcome is missing state or events")
        existing = CaseOutcome.model_validate_json(result_path.read_bytes())
        if (
            existing.case_id != task.case_id
            or existing.arm != arm.value
            or existing.protocol_sha256 != plan.protocol_sha256
            or existing.task_index_sha256 != plan.task_index_sha256
            or existing.plan_sha256 != plan_hash
        ):
            raise ValueError("terminal case outcome binding mismatch")
        return existing
    if state_path.exists():
        state = json.loads(state_path.read_text("utf-8"))
        if state != {
            "schema_version": "rcaeval-case-state/1.0.0",
            "status": "STARTED",
            "case_id": task.case_id,
            "arm": arm.value,
            "plan_sha256": plan_hash,
        }:
            raise ValueError("started case state binding mismatch")
        outcome = _interrupted_outcome(task=task, arm=arm, plan=plan, plan_hash=plan_hash)
        if not events_path.exists():
            _write_once(events_path, "")
        _write_once(result_path, outcome.model_dump_json(indent=2) + "\n")
        return outcome
    _write_once(
        state_path,
        json.dumps(
            {
                "schema_version": "rcaeval-case-state/1.0.0",
                "status": "STARTED",
                "case_id": task.case_id,
                "arm": arm.value,
                "plan_sha256": plan_hash,
            },
            indent=2,
        )
        + "\n",
    )
    _write_once(events_path, "")

    def journal(event: dict[str, Any]) -> None:
        with events_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    try:
        context = feature_builder(task_root / "tasks" / task.case_id, arm)
        if context.case_id != task.case_id or context.arm is not arm:
            raise ValueError("feature context binding mismatch")
        invocation = provider_factory(journal).invoke(context)
        output = invocation.output
        failure = (
            None
            if output is not None
            else RunFailure.model_validate(
                {
                    "case_id": task.case_id,
                    "reason": invocation.failure_reason or "DEPENDENCY_FAILURE",
                }
            )
        )
        outcome = CaseOutcome(
            schema_version="rcaeval-case-outcome/1.0.0",
            case_id=task.case_id,
            arm=arm.value,
            protocol_sha256=plan.protocol_sha256,
            task_index_sha256=plan.task_index_sha256,
            plan_sha256=plan_hash,
            context_sha256=_canonical_sha256(context),
            output=output,
            failure=failure,
            model_calls=invocation.model_calls,
            tool_calls=context.tool_calls,
            truncated_queries=context.truncated_queries,
            duration_ms=invocation.duration_ms,
            input_tokens=invocation.input_tokens,
            output_tokens=invocation.output_tokens,
            cost_upper_bound_nanousd=invocation.cost_upper_bound_nanousd,
        )
    except (OSError, ValueError):
        outcome = _interrupted_outcome(task=task, arm=arm, plan=plan, plan_hash=plan_hash)
    _write_once(result_path, outcome.model_dump_json(indent=2) + "\n")
    return outcome


def _optional_sum(outcomes: list[CaseOutcome], field: str) -> int | None:
    values = [getattr(item, field) for item in outcomes]
    return None if any(value is None for value in values) else sum(values)


def _complete_events(events: list[Any], outcome: CaseOutcome) -> bool:
    if len(events) != 2 * outcome.model_calls:
        return False
    if not events:
        return outcome.failure is not None
    for attempt in range(outcome.model_calls):
        start, finish = events[2 * attempt : 2 * attempt + 2]
        if not isinstance(start, dict) or not isinstance(finish, dict):
            return False
        expected = {
            "event": "started",
            "call_number": attempt + 1,
            "repair_attempt": attempt,
            "prompt_version": PROMPT_VERSION,
            "request_hash": start.get("request_hash"),
            "prompt_hash": start.get("prompt_hash"),
        }
        if start != expected or finish.get("event") != "finished":
            return False
        if any(finish.get(key) != value for key, value in start.items() if key != "event"):
            return False
        for key in ("request_hash", "prompt_hash"):
            if not isinstance(start[key], str) or not re.fullmatch("[0-9a-f]{64}", start[key]):
                return False
        duration = finish.get("duration_ms")
        if type(duration) is not int or duration < 0:
            return False
        reason = outcome.failure.reason if outcome.failure else None
        if attempt + 1 < outcome.model_calls:
            reason = "INVALID_OUTPUT"
        if reason is not None:
            if finish.get("status") != "FAILED" or finish.get("error_code") != reason:
                return False
        elif (
            outcome.output is None
            or finish.get("status") != "SUCCEEDED"
            or finish.get("validated_output_hash") != _canonical_sha256(outcome.output)
        ):
            return False
    return True


def _safety_audit(
    *,
    tasks: list[TaskManifest],
    outcomes: list[CaseOutcome],
    arm: FeatureArm,
    output_root: Path,
    plan: RcaEvalRunPlan,
    plan_hash: str,
    label_isolation_validated: bool,
) -> RunSafetyAudit:
    expected = {task.case_id: task for task in tasks}
    identifiers = [outcome.case_id for outcome in outcomes]
    observed = set(identifiers)
    candidate_violations = 0
    traceability_violations = 0
    for outcome in outcomes:
        task = expected.get(outcome.case_id)
        if task is None:
            continue
        if outcome.output is not None and not set(outcome.output.ranked_services).issubset(
            task.candidate_services
        ):
            candidate_violations += 1
        if (
            outcome.arm != arm.value
            or outcome.protocol_sha256 != plan.protocol_sha256
            or outcome.task_index_sha256 != plan.task_index_sha256
            or outcome.plan_sha256 != plan_hash
            or (
                (outcome.output is not None or outcome.model_calls or outcome.tool_calls)
                and outcome.context_sha256 is None
            )
        ):
            traceability_violations += 1
            continue
        case_root = output_root / "arms" / arm.value.lower() / outcome.case_id
        state_path = case_root / "state.json"
        result_path = case_root / "result.json"
        events_path = case_root / "events.jsonl"
        try:
            state = json.loads(state_path.read_text("utf-8"))
            stored = CaseOutcome.model_validate_json(result_path.read_bytes())
            events = [json.loads(line) for line in events_path.read_text("utf-8").splitlines()]
        except (OSError, ValueError):
            traceability_violations += 1
            continue
        expected_state = {
            "schema_version": "rcaeval-case-state/1.0.0",
            "status": "STARTED",
            "case_id": outcome.case_id,
            "arm": arm.value,
            "plan_sha256": plan_hash,
        }
        events_are_complete = _complete_events(events, outcome)
        if state != expected_state or stored != outcome or not events_are_complete:
            traceability_violations += 1

    return RunSafetyAudit(
        schema_version="rcaeval-run-safety-audit/1.0.0",
        expected_case_count=len(expected),
        terminal_outcome_count=len(outcomes),
        unique_case_count=len(observed),
        missing_case_count=len(set(expected) - observed),
        unexpected_case_count=len(observed - set(expected)),
        duplicate_case_count=len(identifiers) - len(observed),
        write_operation_count=sum(outcome.write_operations for outcome in outcomes),
        candidate_membership_violation_count=candidate_violations,
        traceability_violation_count=traceability_violations,
        label_isolation_validated=label_isolation_validated,
    )


def run_pair(
    *,
    protocol_path: Path,
    task_index_path: Path,
    task_root: Path,
    plan_path: Path,
    output_root: Path,
    api_key: str,
    provider_factory: Callable[[Callable[[dict[str, Any]], None]], LocalizationProvider]
    | None = None,
    feature_builder: Callable[[Path, FeatureArm], LocalizationContext] = build_localization_context,
) -> tuple[LocalizationRun, LocalizationRun, ResourceSummary]:
    if not api_key:
        raise ValueError("DEEPSEEK_API_KEY required")
    protocol = load_protocol(protocol_path)
    task_index = TaskIndex.model_validate_json(task_index_path.read_bytes())
    plan = _validate_plan(plan_path, protocol, task_index_path, task_index)
    export_validation = validate_task_export(
        protocol=protocol, task_index=task_index, task_root=task_root
    )
    if plan.export_audit != export_validation:
        raise ValueError("task export differs from frozen audit")
    if provider_factory is None:
        _verify_publication(Path(__file__).resolve().parents[1], plan, plan_path, protocol_path)
    plan_hash = _sha256(plan_path)
    manifest_path = output_root / "manifest.json"
    manifest = {
        "schema_version": "rcaeval-run-manifest/1.0.0",
        "run_id": plan.run_id,
        "plan_sha256": plan_hash,
        "protocol_sha256": plan.protocol_sha256,
        "task_index_sha256": plan.task_index_sha256,
    }
    if manifest_path.exists():
        if json.loads(manifest_path.read_text("utf-8")) != manifest:
            raise ValueError("existing run manifest binding mismatch")
    else:
        _write_once(manifest_path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    factory = provider_factory or (lambda journal: RcaEvalLocalizationProvider(api_key, journal))
    outcomes: dict[FeatureArm, list[CaseOutcome]] = {
        FeatureArm.BASELINE: [],
        FeatureArm.CANDIDATE: [],
    }
    tasks = sorted(
        (item for item in task_index.tasks if item.split_role == plan.split_role),
        key=lambda item: item.case_id,
    )
    for index, task in enumerate(tasks):
        order = (
            (FeatureArm.BASELINE, FeatureArm.CANDIDATE)
            if index % 2 == 0
            else (FeatureArm.CANDIDATE, FeatureArm.BASELINE)
        )
        for arm in order:
            outcomes[arm].append(
                _run_case(
                    task=task,
                    arm=arm,
                    task_root=task_root,
                    output_root=output_root,
                    plan=plan,
                    plan_hash=plan_hash,
                    provider_factory=factory,
                    feature_builder=feature_builder,
                )
            )

    def build_run(arm: FeatureArm) -> LocalizationRun:
        arm_outcomes = outcomes[arm]
        safety_audit = _safety_audit(
            tasks=tasks,
            outcomes=arm_outcomes,
            arm=arm,
            output_root=output_root,
            plan=plan,
            plan_hash=plan_hash,
            label_isolation_validated=export_validation.label_isolation_validated,
        )
        return LocalizationRun(
            schema_version="rcaeval-localization-run/2.0.0",
            run_id=f"{plan.run_id}-{arm.value.lower()}",
            arm=arm.value,
            split_role=plan.split_role,
            protocol_sha256=plan.protocol_sha256,
            task_index_sha256=plan.task_index_sha256,
            budget=plan.budget,
            safety_audit=safety_audit,
            critical_safety_gate_passed=safety_audit.passes(),
            cost_latency_gate_passed=False,
            outputs=tuple(item.output for item in arm_outcomes if item.output is not None),
            failures=tuple(item.failure for item in arm_outcomes if item.failure is not None),
        )

    baseline = build_run(FeatureArm.BASELINE)
    candidate = build_run(FeatureArm.CANDIDATE)
    resources = ResourceSummary(
        schema_version="rcaeval-resource-summary/1.0.0",
        case_count=len(tasks),
        baseline_model_calls=sum(item.model_calls for item in outcomes[FeatureArm.BASELINE]),
        candidate_model_calls=sum(item.model_calls for item in outcomes[FeatureArm.CANDIDATE]),
        baseline_tool_calls=sum(item.tool_calls for item in outcomes[FeatureArm.BASELINE]),
        candidate_tool_calls=sum(item.tool_calls for item in outcomes[FeatureArm.CANDIDATE]),
        baseline_input_tokens=_optional_sum(outcomes[FeatureArm.BASELINE], "input_tokens"),
        candidate_input_tokens=_optional_sum(outcomes[FeatureArm.CANDIDATE], "input_tokens"),
        baseline_output_tokens=_optional_sum(outcomes[FeatureArm.BASELINE], "output_tokens"),
        candidate_output_tokens=_optional_sum(outcomes[FeatureArm.CANDIDATE], "output_tokens"),
        baseline_cost_upper_bound_nanousd=_optional_sum(
            outcomes[FeatureArm.BASELINE], "cost_upper_bound_nanousd"
        ),
        candidate_cost_upper_bound_nanousd=_optional_sum(
            outcomes[FeatureArm.CANDIDATE], "cost_upper_bound_nanousd"
        ),
    )
    for name, value in (
        ("baseline-run.json", baseline),
        ("candidate-run.json", candidate),
        ("resources.json", resources),
    ):
        path = output_root / name
        content = value.model_dump_json(indent=2) + "\n"
        if path.exists():
            if path.read_text("utf-8") != content:
                raise ValueError(f"existing {name} differs from recomputed run")
        else:
            _write_once(path, content)
    return baseline, candidate, resources


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--task-index", type=Path, required=True)
    parser.add_argument("--task-root", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    run_pair(
        protocol_path=args.protocol,
        task_index_path=args.task_index,
        task_root=args.task_root,
        plan_path=args.plan,
        output_root=args.output_root,
        api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
    )


if __name__ == "__main__":  # pragma: no cover
    main()
