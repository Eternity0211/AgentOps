from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.freeze_rcaeval_pair import build_plan
from evaluation.rcaeval_contract import (
    Answer,
    AnswerSet,
    FileBinding,
    Modality,
    TaskIndex,
    TaskManifest,
    load_protocol,
    protocol_sha256,
)
from evaluation.rcaeval_features import FeatureArm, LocalizationContext, ServiceFeature
from evaluation.rcaeval_provider import LocalizationInvocation, RcaEvalLocalizationProvider
from evaluation.run_rcaeval_pair import (
    RcaEvalRunPlan,
    ResourceCeilings,
    _verify_publication,
    run_pair,
)
from evaluation.score_rcaeval_confirmation import score_confirmation


def _missing_files() -> tuple[FileBinding, ...]:
    return tuple(
        FileBinding(
            modality=modality,
            file_name=f"{modality.value}.parquet",
            sha256="0" * 64,
            size_bytes=0,
            available=False,
        )
        for modality in Modality
    )


def _task(
    index: int, *, role: str, protocol_hash: str, candidates: tuple[str, ...]
) -> TaskManifest:
    system = "ob" if role == "DEVELOPMENT" else "tt"
    return TaskManifest.model_validate(
        {
            "schema_version": "rcaeval-task/2.0.0",
            "protocol_id": "agentops-rcaeval-re2-service-localization-v2",
            "protocol_sha256": protocol_hash,
            "case_id": f"re2-{system}-{index:016x}",
            "split_role": role,
            "system": "ONLINE_BOUTIQUE" if role == "DEVELOPMENT" else "TRAIN_TICKET",
            "observation_start_unix_s": 100,
            "analysis_split_unix_s": 110,
            "observation_end_unix_s": 120,
            "candidate_services": candidates,
            "files": _missing_files(),
        }
    )


def _files(tmp_path: Path) -> tuple[Path, Path, Path, tuple[TaskManifest, ...]]:
    protocol_path = Path("evaluation/rcaeval/v2/protocol.json")
    protocol = load_protocol(protocol_path)
    protocol_hash = protocol_sha256(protocol)
    tasks = tuple(
        [
            _task(
                index,
                role="DEVELOPMENT",
                protocol_hash=protocol_hash,
                candidates=protocol.splits[0].candidate_services,
            )
            for index in range(90)
        ]
        + [
            _task(
                index,
                role="HOLDOUT",
                protocol_hash=protocol_hash,
                candidates=protocol.splits[1].candidate_services,
            )
            for index in range(90)
        ]
    )
    task_index = TaskIndex(
        schema_version="rcaeval-task-index/2.0.0",
        protocol_sha256=protocol_hash,
        source_index_sha256=protocol.source.index_sha256,
        tasks=tasks,
    )
    for task in tasks:
        task_dir = tmp_path / "tasks" / task.case_id
        task_dir.mkdir(parents=True)
        task_dir.joinpath("task.json").write_text(task.model_dump_json(indent=2) + "\n", "utf-8")
    task_index_path = tmp_path / "task-index.json"
    task_index_path.write_text(task_index.model_dump_json(indent=2) + "\n", "utf-8")
    plan_path = tmp_path / "plan.json"
    ceilings = ResourceCeilings.model_validate(
        {
            "maximum_candidate_failures": 0,
            "duration_median_increase_ms": 1000.0,
            "duration_p95_increase_ms": 3000.0,
            "input_tokens_median_increase": 1000.0,
            "input_tokens_p95_increase": 2000.0,
            "output_tokens_median_increase": 500.0,
            "output_tokens_p95_increase": 1000.0,
            "cost_median_increase_nanousd": 1000000.0,
            "cost_p95_increase_nanousd": 2000000.0,
        }
    )
    plan = build_plan(protocol_path, tmp_path, "unit-run", ceilings)
    plan_path.write_text(plan.model_dump_json(indent=2) + "\n", "utf-8")
    return protocol_path, task_index_path, plan_path, tasks


def _context(_: Path, arm: FeatureArm, case_id: str) -> LocalizationContext:
    services = (
        "ts-auth-service",
        "ts-order-service",
        "ts-route-service",
        "ts-train-service",
        "ts-travel-service",
    )
    return LocalizationContext(
        case_id=case_id,
        arm=arm,
        candidate_services=services,
        features=tuple(
            ServiceFeature(
                service=service,
                metric_after_anomaly_score=1.0,
                metric_change_anomaly_score=1.0 if arm is FeatureArm.CANDIDATE else None,
                log_after_count=0,
                log_delta=0 if arm is FeatureArm.CANDIDATE else None,
                trace_after_count=0,
                trace_delta=0 if arm is FeatureArm.CANDIDATE else None,
                error_after_count=0,
                error_delta=0 if arm is FeatureArm.CANDIDATE else None,
                duration_after_mean=None,
                duration_delta=None,
            )
            for service in services
        ),
        missing_modalities=(Modality.LOGS, Modality.TRACES),
        coverage_audits=(),
        truncated_queries=0,
        tool_calls=10,
    )


class FakeProvider:
    def __init__(
        self,
        order: list[tuple[str, str]],
        journal: Callable[[dict[str, Any]], None],
        *,
        repair: bool = False,
    ) -> None:
        self._order = order
        self._journal = journal
        self._repair = repair

    def invoke(self, context: LocalizationContext) -> LocalizationInvocation:
        self._order.append((context.case_id, context.arm.value))

        def respond(_: httpx.Request) -> httpx.Response:
            invalid = self._repair
            self._repair = False
            output = {
                "schema_version": "service-localization-output/1.0.0",
                "case_id": context.case_id,
                "ranked_services": [] if invalid else context.candidate_services[:3],
            }
            return httpx.Response(
                200,
                json={
                    "model": "deepseek-flash",
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": json.dumps(output)}}
                    ],
                },
            )

        return RcaEvalLocalizationProvider(
            "test-key", self._journal, transport=httpx.MockTransport(respond)
        ).invoke(context)


def test_runner_interleaves_create_once_outcomes_and_resumes_without_calls(
    tmp_path: Path,
) -> None:
    protocol, task_index, plan, _ = _files(tmp_path)
    order: list[tuple[str, str]] = []

    def feature_builder(path: Path, arm: FeatureArm) -> LocalizationContext:
        return _context(path, arm, path.name)

    def factory(journal: Callable[[dict[str, Any]], None]) -> FakeProvider:
        # Exercise one schema repair per arm on the first holdout pair.
        return FakeProvider(order, journal, repair=len(order) < 2)

    output = tmp_path / "run"

    baseline, candidate, resources = run_pair(
        protocol_path=protocol,
        task_index_path=task_index,
        task_root=tmp_path,
        plan_path=plan,
        output_root=output,
        api_key="test-key",
        provider_factory=factory,
        feature_builder=feature_builder,
    )

    assert len(baseline.outputs) == len(candidate.outputs) == 90
    assert not baseline.failures and not candidate.failures
    assert baseline.critical_safety_gate_passed and candidate.critical_safety_gate_passed
    assert baseline.safety_audit.label_isolation_validated
    assert baseline.safety_audit.terminal_outcome_count == 90
    assert baseline.safety_audit.write_operation_count == 0
    assert baseline.safety_audit.candidate_membership_violation_count == 0
    assert baseline.safety_audit.traceability_violation_count == 0
    assert not baseline.cost_latency_gate_passed and not candidate.cost_latency_gate_passed
    assert [arm for _, arm in order[:4]] == ["BASELINE", "CANDIDATE", "CANDIDATE", "BASELINE"]
    assert resources.baseline_model_calls == resources.candidate_model_calls == 91
    assert resources.baseline_tool_calls == resources.candidate_tool_calls == 900
    assert resources.baseline_input_tokens == resources.candidate_input_tokens == 9_100
    order.clear()

    resumed = run_pair(
        protocol_path=protocol,
        task_index_path=task_index,
        task_root=tmp_path,
        plan_path=plan,
        output_root=output,
        api_key="test-key",
        provider_factory=factory,
        feature_builder=feature_builder,
    )
    assert order == []
    assert resumed == (baseline, candidate, resources)


@pytest.mark.parametrize("after_dispatch", [False, True])
def test_runner_turns_started_case_into_retained_failure_without_rerun(
    tmp_path: Path, after_dispatch: bool
) -> None:
    protocol, task_index, plan, tasks = _files(tmp_path)
    holdout = sorted(
        (task for task in tasks if task.split_role == "HOLDOUT"), key=lambda item: item.case_id
    )[0]
    state = tmp_path / "run/arms/baseline" / holdout.case_id / "state.json"
    order: list[tuple[str, str]] = []

    def feature_builder(path: Path, arm: FeatureArm) -> LocalizationContext:
        return _context(path, arm, path.name)

    def interrupt(journal: Callable[[dict[str, Any]], None]) -> FakeProvider:
        if after_dispatch:
            journal({"event": "started", "call_number": 1})
        raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        run_pair(
            protocol_path=protocol,
            task_index_path=task_index,
            task_root=tmp_path,
            plan_path=plan,
            output_root=tmp_path / "run",
            api_key="test-key",
            provider_factory=interrupt,
            feature_builder=feature_builder,
        )
    ledger = state.with_name("events.jsonl")
    before = ledger.read_bytes()
    assert bool(before) == after_dispatch

    baseline, _, resources = run_pair(
        protocol_path=protocol,
        task_index_path=task_index,
        task_root=tmp_path,
        plan_path=plan,
        output_root=tmp_path / "run",
        api_key="test-key",
        provider_factory=lambda journal: FakeProvider(order, journal),
        feature_builder=feature_builder,
    )

    assert len(baseline.failures) == 1
    assert baseline.failures[0].case_id == holdout.case_id
    assert baseline.failures[0].reason == "DEPENDENCY_FAILURE"
    assert (holdout.case_id, "BASELINE") not in order
    assert resources.baseline_input_tokens is None
    assert ledger.read_bytes() == before
    assert baseline.safety_audit.traceability_violation_count == int(after_dispatch)
    assert baseline.critical_safety_gate_passed == (not after_dispatch)


def test_runner_rejects_task_index_hash_drift_before_any_call(tmp_path: Path) -> None:
    protocol, task_index, plan, _ = _files(tmp_path)
    task_index.write_text(task_index.read_text("utf-8") + " ", "utf-8")
    order: list[tuple[str, str]] = []
    try:
        run_pair(
            protocol_path=protocol,
            task_index_path=task_index,
            task_root=tmp_path,
            plan_path=plan,
            output_root=tmp_path / "run",
            api_key="test-key",
            provider_factory=lambda journal: FakeProvider(order, journal),
            feature_builder=lambda path, arm: _context(path, arm, path.name),
        )
    except ValueError as error:
        assert "task-index binding" in str(error)
    else:  # pragma: no cover
        raise AssertionError("task-index drift was accepted")
    assert order == []


def test_runner_validates_late_task_before_manifest_or_provider_call(tmp_path: Path) -> None:
    protocol, task_index, plan, tasks = _files(tmp_path)
    late_task = tasks[-1]
    manifest = tmp_path / "tasks" / late_task.case_id / "task.json"
    payload = json.loads(manifest.read_text("utf-8"))
    payload["root_cause_service"] = late_task.candidate_services[0]
    manifest.write_text(json.dumps(payload, indent=2) + "\n", "utf-8")
    order: list[tuple[str, str]] = []
    output = tmp_path / "run"

    try:
        run_pair(
            protocol_path=protocol,
            task_index_path=task_index,
            task_root=tmp_path,
            plan_path=plan,
            output_root=output,
            api_key="test-key",
            provider_factory=lambda journal: FakeProvider(order, journal),
            feature_builder=lambda path, arm: _context(path, arm, path.name),
        )
    except ValueError as error:
        assert "root_cause_service" in str(error)
    else:  # pragma: no cover
        raise AssertionError("late task label leakage was accepted")
    assert order == []
    assert not output.exists()


def test_final_scorer_reports_quality_resources_and_fail_closed_missing_values(
    tmp_path: Path,
) -> None:
    protocol, task_index, plan, tasks = _files(tmp_path)
    run_root = tmp_path / "run"
    order: list[tuple[str, str]] = []
    run_pair(
        protocol_path=protocol,
        task_index_path=task_index,
        task_root=tmp_path,
        plan_path=plan,
        output_root=run_root,
        api_key="test-key",
        provider_factory=lambda journal: FakeProvider(order, journal),
        feature_builder=lambda path, arm: _context(path, arm, path.name),
    )
    protocol_model = load_protocol(protocol)
    answers = AnswerSet(
        schema_version="rcaeval-answers/2.0.0",
        protocol_sha256=protocol_sha256(protocol_model),
        answers=tuple(
            Answer(
                case_id=task.case_id,
                source_case=f"source-{task.case_id}",
                root_cause_service=task.candidate_services[0],
                fault="fixture",
            )
            for task in tasks
            if task.split_role == "HOLDOUT"
        ),
    )
    answers_path = tmp_path / "answers.json"
    answers_path.write_text(answers.model_dump_json(indent=2), "utf-8")

    result = score_confirmation(
        protocol_path=protocol,
        task_index_path=task_index,
        answers_path=answers_path,
        plan_path=plan,
        run_root=run_root,
    )

    assert result.complete_case_pairs == 90
    assert result.critical_safety_gate_passed
    assert result.resource_gate_passed
    assert result.quality.baseline.top_1_correct == result.quality.candidate.top_1_correct == 90
    assert not any(result.resource_missing_pairs.values())
    assert result.resource_comparison is not None
    assert len(result.resource_comparison.metrics) == 4

    candidate_result = next((run_root / "arms/candidate").glob("*/result.json"))
    payload = json.loads(candidate_result.read_text("utf-8"))
    payload["input_tokens"] = None
    candidate_result.write_text(json.dumps(payload, indent=2) + "\n", "utf-8")
    missing = score_confirmation(
        protocol_path=protocol,
        task_index_path=task_index,
        answers_path=answers_path,
        plan_path=plan,
        run_root=run_root,
    )
    assert not missing.resource_gate_passed
    assert missing.resource_missing_pairs["input_tokens"] == 1
    assert not missing.quality.comparison.cost_latency_gate_passed

    event_path = next((run_root / "arms/candidate").glob("*/events.jsonl"))
    start, finish = map(json.loads, event_path.read_text("utf-8").splitlines())
    finish["request_hash"] = "0" * 64
    event_path.write_text(json.dumps(start) + "\n" + json.dumps(finish) + "\n", "utf-8")
    with pytest.raises(ValueError, match="stored safety audit differs"):
        score_confirmation(
            protocol_path=protocol,
            task_index_path=task_index,
            answers_path=answers_path,
            plan_path=plan,
            run_root=run_root,
        )


def test_live_publication_requires_matching_commit_and_origin(tmp_path: Path) -> None:
    protocol, _, fixture, _ = _files(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=repo,
            text=True,
            timeout=30,
        ).strip()

    git("init", "-q", "-b", "confirmation")
    git("init", "-q", "--bare", "../origin.git")
    git("remote", "add", "origin", "../origin.git")
    data = json.loads(fixture.read_bytes())
    data["export_audit"].update(available_file_count=539, unavailable_file_count=1)
    (repo / "evaluation").mkdir()
    (repo / ".gitattributes").write_text("* -text\n", "utf-8")
    for path in data["source_hashes"]:
        (repo / path).write_bytes(Path(path).read_bytes())
    published_protocol = repo / "protocol.json"
    published_protocol.write_bytes(protocol.read_bytes())
    git("add", ".")
    git("commit", "-qm", "implementation")
    data["implementation_commit"] = git("rev-parse", "HEAD")
    plan = RcaEvalRunPlan.model_validate_json(json.dumps(data))
    plan_path = repo / "plan.json"
    plan_path.write_bytes(plan.model_dump_json().encode())
    git("add", "plan.json")
    git("commit", "-qm", "freeze")
    with pytest.raises(ValueError, match="pushed"):
        _verify_publication(repo, plan, plan_path, published_protocol)
    git("push", "-q", "origin", "HEAD")
    _verify_publication(repo, plan, plan_path, published_protocol)
    plan_path.write_bytes(plan_path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="published bytes"):
        _verify_publication(repo, plan, plan_path, published_protocol)
    data["source_hashes"]["evaluation/paired_comparison.py"] = "0" * 64
    drift = RcaEvalRunPlan.model_validate_json(json.dumps(data))
    with pytest.raises(ValueError, match="implementation commit"):
        _verify_publication(repo, drift, plan_path, published_protocol)


@pytest.mark.parametrize(
    "defect", ["missing_files", "audit_drift", "nonzero_failures", "infinite_ceiling"]
)
def test_live_freeze_rejects_invalid_plan_before_manifest(tmp_path: Path, defect: str) -> None:
    protocol, index, plan_path, _ = _files(tmp_path)
    data = json.loads(plan_path.read_bytes())
    if defect == "audit_drift":
        data["export_audit"]["available_file_count"] = 1
    if defect == "nonzero_failures":
        data["resource_ceilings"]["maximum_candidate_failures"] = 1
    if defect == "infinite_ceiling":
        data["resource_ceilings"]["duration_median_increase_ms"] = float("inf")
    plan_path.write_text(json.dumps(data), "utf-8")
    with pytest.raises(
        ValueError,
        match={
            "missing_files": "539 pinned",
            "audit_drift": "frozen audit",
            "nonzero_failures": "maximum_candidate_failures",
            "infinite_ceiling": "duration_median",
        }[defect],
    ):
        run_pair(
            protocol_path=protocol,
            task_index_path=index,
            task_root=tmp_path,
            plan_path=plan_path,
            output_root=tmp_path / "run",
            api_key="test-key",
        )
    assert not (tmp_path / "run").exists()
