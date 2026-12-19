"""Prepare the RCAEval holdout plan without provider access or evaluator answers."""

from __future__ import annotations

import argparse
from pathlib import Path

from evaluation.rcaeval_contract import (
    TaskIndex,
    load_protocol,
    protocol_sha256,
    validate_task_export,
)
from evaluation.run_rcaeval_pair import (
    RUN_SOURCES,
    ProviderSettings,
    RcaEvalRunPlan,
    ResourceCeilings,
    _git,
    _sha256,
    verify_frozen_sources,
)


def build_plan(
    protocol_path: Path, task_root: Path, run_id: str, ceilings: ResourceCeilings
) -> RcaEvalRunPlan:
    root = Path(__file__).resolve().parents[1]
    protocol = load_protocol(protocol_path)
    index_path = task_root / "task-index.json"
    index = TaskIndex.model_validate_json(index_path.read_bytes())
    audit = validate_task_export(protocol=protocol, task_index=index, task_root=task_root)
    return RcaEvalRunPlan(
        schema_version="rcaeval-run-plan/2.0.0",
        status="FROZEN_BEFORE_PROVIDER_CALLS",
        run_id=run_id,
        implementation_commit=_git(root, "rev-parse", "HEAD").decode().strip(),
        protocol_sha256=protocol_sha256(protocol),
        task_index_sha256=_sha256(index_path),
        export_audit=audit,
        source_hashes={name: _sha256(root / name) for name in RUN_SOURCES},
        split_role="HOLDOUT",
        expected_cases=90,
        arms=("BASELINE", "CANDIDATE"),
        interleaving="ALTERNATE_BY_SORTED_CASE_INDEX",
        budget=protocol.budget,
        provider=ProviderSettings(
            model="deepseek-flash",
            thinking="disabled",
            temperature=0,
            max_tokens=512,
            max_repair_attempts=1,
        ),
        resource_ceilings=ceilings,
        failure_policy=(
            "Retain every terminal outcome; interrupted or invalid cases are misses and are "
            "never rerun."
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--task-root", type=Path, required=True)
    parser.add_argument("--source-index", type=Path, required=True)
    parser.add_argument("--ceilings", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if _sha256(args.source_index) != load_protocol(args.protocol).source.index_sha256:
        raise ValueError("source index differs from frozen pin")
    ceilings = ResourceCeilings.model_validate_json(args.ceilings.read_bytes())
    plan = build_plan(args.protocol, args.task_root, args.run_id, ceilings)
    verify_frozen_sources(Path(__file__).resolve().parents[1], plan)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(plan.model_dump_json(indent=2) + "\n")


if __name__ == "__main__":
    main()
