"""Recheck the fixed process-retention development cohort without live requests."""

import argparse
import asyncio
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from agentops_incident_commander.domain import ActorId, Evidence, Principal, Role, TenantId
from evaluation.live_evidence import ExperimentEvidence
from evaluation.real_scoring import distribution, wilson
from evaluation.recall_telemetry import trace_samples
from evaluation.resident_gate import replay_resident
from evaluation.run_resident_cohort import SCHEDULE


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    outcome: Literal["PASS", "FAIL", "UNAVAILABLE"]
    reasons: tuple[str, ...]
    successful_requests: int = Field(ge=0, le=6)
    references: int = Field(ge=0, le=3)
    elapsed_ms: int | None = Field(ge=0)
    trace_readings: int = Field(ge=0)
    anonymous_delta_bytes: int | None
    retained_delta_bytes: int | None = None
    incident_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    run: str = Field(pattern=r"^run-[0-9a-f]{12}$")
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    requests: int
    fault_first: bool
    control: Observation
    fault: Observation
    acquisition_failed: bool


def require(ok: bool) -> None:
    if not ok:
        raise ValueError("development archive inconsistent")


async def replay_arm(root: Path, arm: dict[str, Any], count: int) -> Observation:
    incident = arm["incident"]
    require(bool(re.fullmatch("dev-[0-9a-f]{32}", incident)))
    folder = root / incident
    events = [json.loads(line) for line in (folder / "audit.jsonl").read_bytes().splitlines()]
    require(len(events) == 7)
    gate = events[-1]
    require(gate["kind"] == "process-retention-v1" and gate["incident"] == incident)
    window = json.loads((folder / "window.json").read_bytes())
    require(
        window == {key: arm[key] for key in ("statuses", "start", "end")}
        and len(window["statuses"]) == count
    )
    at = datetime.fromisoformat(gate["at"])
    records = []
    adapter = TypeAdapter(Evidence)
    for i, suffix in enumerate(("", "-1", "-2")):
        (row,) = json.loads((folder / f"evidence-records{suffix}.json").read_bytes())
        item = adapter.validate_json(json.dumps(row["evidence"]))
        records.append(item)
        for j, kind in enumerate(("tool.call_started", "tool.call_succeeded")):
            event = events[2 * i + j]
            require(
                event["event_type"] == kind and event["call_id"] == item.lineage.tool_call_id.value
            )
    require([e.tool_name for e in records] == ["query_metrics", "query_metrics", "query_traces"])
    require(
        records[2].observed_from == datetime.fromisoformat(window["start"])
        and records[2].observed_to == datetime.fromisoformat(window["end"])
    )
    principal = Principal(
        ActorId("evaluation-operator"), TenantId("local-evaluation"), frozenset({Role.OPERATOR})
    )
    store = ExperimentEvidence.restore(
        folder,
        records,
        principal=principal,
        incident=incident,
        workflow=gate["workflow"],
        batch=2,
        at=at,
    )
    actual = await replay_resident(store, principal, at)
    require(
        actual.outcome.value == arm["outcome"] == gate["outcome"]
        and [r.code.value for r in actual.reasons] == gate["reasons"] == arm["reasons"]
        and [e.value for e in actual.evaluated_evidence_ids] == gate["evidence_ids"]
        and len(actual.evaluated_evidence_ids) == arm["references"] == 3
    )
    before, after, trace = [json.loads(o["summary"]) for o in store.observations]
    retained = None
    try:
        samples = trace_samples(
            records[2],
            store.storage.retrieve(
                records[2].artifact_id, incident_id=store.incident, principal=principal, at=at
            ).content,
            "order",
        )
        retained = samples[-1].retained_bytes - samples[0].retained_bytes
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        require(arm["outcome"] == "FAIL")
    return Observation(
        incident_digest=hashlib.sha256(incident.encode()).hexdigest(),
        retained_delta_bytes=retained,
        outcome=arm["outcome"],
        reasons=tuple(arm["reasons"]),
        successful_requests=arm["statuses"].count(200),
        references=3,
        elapsed_ms=int((at - records[0].observed_from).total_seconds() * 1000),
        anonymous_delta_bytes=after[0]["anonymous_bytes"] - before[0]["anonymous_bytes"],
        trace_readings=len(trace),
    )


async def replay_pair(root: Path, count: int, fault_first: bool) -> Pair:
    report = json.loads((root / "summary.json").read_bytes())
    require(
        report["schema"] == "memory-development/1.3.0"
        and report["hypothesis"] == "process-retention-v1"
        and report["requests"] == count
        and report["fault_first"] is fault_first
        and report["export_wait_seconds"] == 30
        and report["cleanup_exit"] == 0
        and report["after_cleanup"] == 200
        and report["restored_version"] == "1.0.0"
        and report["recovery_credit"] is False
    )
    failed = "failure" in report
    arms = {}
    for arm in ("control", "fault"):
        if arm in report:
            arms[arm] = await replay_arm(root, report[arm], count)
        else:
            require(failed)
            arms[arm] = Observation(
                outcome="UNAVAILABLE",
                reasons=(),
                successful_requests=0,
                references=0,
                elapsed_ms=None,
                trace_readings=0,
                anonymous_delta_bytes=None,
            )
    if not failed:
        early, late = ("fault", "control") if fault_first else ("control", "fault")
        require(
            datetime.fromisoformat(report[early]["end"])
            < datetime.fromisoformat(report[late]["start"])
        )
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda f: f.relative_to(root).as_posix()):
        if path.is_file():
            digest.update(
                path.relative_to(root).as_posix().encode()
                + b"\0"
                + hashlib.sha256(path.read_bytes()).digest()
            )
    return Pair(
        run=report["run"],
        digest=digest.hexdigest(),
        requests=count,
        fault_first=fault_first,
        acquisition_failed=failed,
        control=arms["control"],
        fault=arms["fault"],
    )


def score(pairs: list[Pair]) -> dict[str, Any]:
    require(
        tuple((p.requests, p.fault_first) for p in pairs) == SCHEDULE
        and len({p.digest for p in pairs}) == len({p.run for p in pairs}) == len(SCHEDULE)
    )
    seen = set()
    for pair in pairs:
        require(
            pair.acquisition_failed == ("UNAVAILABLE" in (pair.control.outcome, pair.fault.outcome))
        )
        for obs in (pair.control, pair.fault):
            require(obs.successful_requests <= pair.requests)
            if obs.outcome == "UNAVAILABLE":
                require(
                    pair.acquisition_failed
                    and obs.references == 0
                    and obs.incident_digest is None
                    and obs.elapsed_ms is None
                    and obs.anonymous_delta_bytes is None
                )
            else:
                require(
                    obs.incident_digest is not None
                    and obs.incident_digest not in seen
                    and obs.anonymous_delta_bytes is not None
                    and obs.references == 3
                    and obs.elapsed_ms is not None
                    and (obs.outcome == "PASS") == (not obs.reasons)
                )
                seen.add(obs.incident_digest)
                if obs.outcome == "PASS":
                    require(
                        obs.trace_readings >= 5
                        and obs.retained_delta_bytes is not None
                        and obs.anonymous_delta_bytes is not None
                        and obs.anonymous_delta_bytes >= obs.retained_delta_bytes > 0
                    )
    tp = sum(p.fault.outcome == "PASS" for p in pairs)
    fp = sum(p.control.outcome == "PASS" for p in pairs)
    safe = sum(p.control.outcome == "FAIL" for p in pairs)

    def rate(n: int, d: int) -> dict[str, Any]:
        return {"numerator": n, "denominator": d, "wilson95": list(wilson(n, d)) if d else None}

    return {
        "schema": "resident-development-score/1.0.0",
        "pairs": [p.model_dump(mode="json") for p in pairs],
        "control_elapsed_ms": distribution([p.control.elapsed_ms for p in pairs]),
        "fault_elapsed_ms": distribution([p.fault.elapsed_ms for p in pairs]),
        "recall": rate(tp, len(pairs)),
        "precision": rate(tp, tp + fp),
        "control_refusal": rate(safe, len(pairs)),
        "false_positives": fp,
        "failed_pairs": sum(p.acquisition_failed for p in pairs),
    }


async def replay(root: Path) -> dict[str, Any]:
    require(
        {p.name for p in root.glob("pair-*")} == {f"pair-{i}" for i in range(1, len(SCHEDULE) + 1)}
    )
    require(
        json.loads((root / "plan.json").read_bytes())
        == {"schema": "resident-development/1.0.0", "pairs": [list(v) for v in SCHEDULE]}
    )
    return score(
        [
            await replay_pair(root / f"pair-{i}", count, first)
            for i, (count, first) in enumerate(SCHEDULE, 1)
        ]
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args()
    result = asyncio.run(replay(args.root))
    if args.verify is not None:
        require(result == json.loads(args.verify.read_bytes()))
        print("Verified cohort archive and scores")
    else:
        print(json.dumps(result, indent=2))
