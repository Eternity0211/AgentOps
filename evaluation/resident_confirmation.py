"""Single-use process-retention comparison. Only dispatch touches the simulator."""

import argparse
import asyncio
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from agentops_incident_commander.domain import (
    ActorId,
    Evidence,
    EvidenceId,
    Principal,
    Role,
    TenantId,
)
from evaluation.live_evidence import ExperimentEvidence
from evaluation.resident_gate import ResidentRule, replay_resident
from evaluation.run_live_diagnosis import ROOT
from evaluation.run_resident_cohort import SCHEDULE, run
from evaluation.score_resident_cohort import Pair, replay, require, score

PLAN = ROOT / "evaluation/recall_confirmation/v1/plan.json"
ARCHIVE = ROOT / "artifacts/retention-confirmation/v1"
DEVELOPMENT = ROOT / "evaluation/recall_development/resident-v1.json"


def command(*args: str) -> str:
    return subprocess.run(
        args, cwd=ROOT, check=True, capture_output=True, text=True, timeout=20
    ).stdout.strip()


def preflight() -> str:
    plan = json.loads(PLAN.read_bytes())
    require(plan["pairs"] == [list(p) for p in SCHEDULE])
    require(hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == plan["runner_sha256"])
    revision = command(
        "git",
        "log",
        "-1",
        "--format=%H",
        "--diff-filter=A",
        "--",
        PLAN.relative_to(ROOT).as_posix(),
    )
    require(
        bool(revision)
        and revision
        == command("git", "rev-parse", "HEAD")
        == command("git", "rev-parse", "@{upstream}")
    )
    require(command("git", "rev-parse", "HEAD^") == plan["base"])
    command(
        "git", "diff", "--exit-code", "HEAD", "--", "evaluation", "src", "compose.yaml", "uv.lock"
    )
    command(
        "git",
        "diff",
        "--exit-code",
        plan["base"],
        "--",
        "src",
        "compose.yaml",
        "uv.lock",
        "evaluation",
        ":(exclude)evaluation/resident_confirmation.py",
        ":(exclude)evaluation/recall_confirmation/v1/plan.json",
    )
    require(
        command("docker", "image", "inspect", "agentops-simulator:local", "--format", "{{.Id}}")
        == plan["image"]
    )
    require(
        command("docker", "inspect", "agentops-order-1", "--format", "{{.Image}}") == plan["image"]
    )
    return revision


def dispatch() -> None:
    revision = preflight()
    ARCHIVE.mkdir(parents=True, exist_ok=False)
    with (ARCHIVE / "dispatch.json").open("x", encoding="utf8") as stream:
        json.dump(
            {
                "revision": revision,
                "plan": hashlib.sha256(PLAN.read_bytes()).hexdigest(),
                "at": datetime.now(UTC).isoformat(),
            },
            stream,
        )
    run(ARCHIVE / "raw")


def distinct(pairs: list[Pair], development: list[Pair]) -> None:
    for attribute in ("run", "digest"):
        require(
            not {getattr(p, attribute) for p in pairs}
            & {getattr(p, attribute) for p in development}
        )
    old = {o.incident_digest for p in development for o in (p.control, p.fault)}
    require(
        all(
            o.incident_digest not in old
            for p in pairs
            for o in (p.control, p.fault)
            if o.incident_digest
        )
    )


def paired_difference(left: list[bool], right: list[bool]) -> dict[str, Any]:
    require(len(left) == len(right) == len(SCHEDULE))
    changes = [int(b) - int(a) for a, b in zip(left, right, strict=True)]
    n = len(changes)
    draws = sorted(sum(sample) / n for sample in product(changes, repeat=n))
    return {
        "delta": sum(changes) / n,
        "wins": changes.count(1),
        "losses": changes.count(-1),
        "paired_bootstrap95": [draws[int(0.025 * len(draws))], draws[int(0.975 * len(draws))]],
    }


def compare(original: list[Pair], candidate: list[Pair]) -> dict[str, Any]:
    baseline = score(original)
    treatment = score(candidate)
    for a, b in zip(original, candidate, strict=True):
        require(a.digest == b.digest and a.run == b.run)
        for left, right in ((a.control, b.control), (a.fault, b.fault)):
            require(
                left.model_dump(exclude={"outcome", "reasons"})
                == right.model_dump(exclude={"outcome", "reasons"})
            )
            require(
                left.outcome == right.outcome
                or (left.outcome == "PASS" and right.outcome == "FAIL")
            )
    return {
        "schema": "process-retention-comparison/1.0.0",
        "shared_capture": baseline["pairs"],
        "v2_decisions": [
            {
                arm: getattr(p, arm).model_dump(mode="json", include={"outcome", "reasons"})
                for arm in ("control", "fault")
            }
            for p in candidate
        ],
        "capture_elapsed_ms": {
            key: baseline[key] for key in ("control_elapsed_ms", "fault_elapsed_ms")
        },
        "failed_pairs": baseline["failed_pairs"],
        "metrics": {
            key: {"v1": baseline[key], "v2": treatment[key]}
            for key in ("precision", "recall", "control_refusal")
        },
        "recall": paired_difference(
            [p.fault.outcome == "PASS" for p in original],
            [p.fault.outcome == "PASS" for p in candidate],
        ),
        "control_refusal": paired_difference(
            [p.control.outcome == "FAIL" for p in original],
            [p.control.outcome == "FAIL" for p in candidate],
        ),
    }


async def verify(root: Path) -> dict[str, Any]:
    dispatch_record = json.loads((root / "dispatch.json").read_bytes())
    require(dispatch_record["plan"] == hashlib.sha256(PLAN.read_bytes()).hexdigest())
    require(
        dispatch_record["revision"]
        == command(
            "git",
            "log",
            "-1",
            "--format=%H",
            "--diff-filter=A",
            "--",
            PLAN.relative_to(ROOT).as_posix(),
        )
    )
    launched = datetime.fromisoformat(dispatch_record["at"])
    raw = root / "raw"
    baseline = await replay(raw)

    def parse(data: dict[str, Any]) -> list[Pair]:
        return [Pair.model_validate_json(json.dumps(row)) for row in data["pairs"]]

    original = parse(baseline)
    distinct(original, parse(json.loads(DEVELOPMENT.read_bytes())))
    candidate = []
    principal = Principal(
        ActorId("evaluation-operator"), TenantId("local-evaluation"), frozenset({Role.OPERATOR})
    )
    adapter = TypeAdapter(Evidence)
    seen: set[EvidenceId] = set()
    for index, pair in enumerate(original, 1):
        folder = raw / f"pair-{index}"
        summary = json.loads((folder / "summary.json").read_bytes())
        updates = {}
        for arm in ("control", "fault"):
            if arm not in summary:
                continue
            incident = summary[arm]["incident"]
            directory = folder / incident
            gate = json.loads((directory / "audit.jsonl").read_bytes().splitlines()[-1])
            at = datetime.fromisoformat(gate["at"])
            records = [
                adapter.validate_json(json.dumps(json.loads(path.read_bytes())[0]["evidence"]))
                for path in sorted(directory.glob("evidence-records*.json"))
            ]
            require(
                len(records) == 3
                and all(
                    launched <= e.observed_from <= e.collected_at <= at and e.id not in seen
                    for e in records
                )
            )
            seen.update(e.id for e in records)
            store = ExperimentEvidence.restore(
                directory,
                records,
                principal=principal,
                incident=incident,
                workflow=gate["workflow"],
                batch=2,
                at=at,
            )
            order = list(ResidentRule)
            if (index % 2 == 0) == (arm == "fault"):
                order.reverse()
            results = {r: await replay_resident(store, principal, at, rule=r) for r in order}
            first = results[ResidentRule.ORIGINAL]
            second = results[ResidentRule.CONTINUOUS]
            require(
                first.outcome.value == gate["outcome"]
                and set(first.evaluated_evidence_ids)
                == set(second.evaluated_evidence_ids)
                == set(store.records)
            )
            updates[arm] = getattr(pair, arm).model_copy(
                update={
                    "outcome": second.outcome.value,
                    "reasons": tuple(reason.code.value for reason in second.reasons),
                }
            )
        candidate.append(pair.model_copy(update=updates))
    return {"dispatch": dispatch_record, **compare(original, candidate)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("dispatch", "verify"))
    if parser.parse_args().mode == "dispatch":
        dispatch()
    else:
        print(json.dumps(asyncio.run(verify(ARCHIVE)), indent=2))
