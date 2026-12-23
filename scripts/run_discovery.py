"""Isolated, fixed 30-pair development run. No confirmation dispatch."""

import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from dotenv import dotenv_values
from evaluation.autonomous_diagnosis import investigate
from evaluation.live_gateway import local_definitions
from evaluation.observation_snapshot import SnapshotReadAdapter, load_snapshot
from evaluation.recall_batch import Task, read_result, schedule, seal, validate_prefix
from evaluation.recall_model_arm import (
    LOGICAL,
    PROFILE,
    READS,
    STRATEGY,
    Recorder,
    decisions,
)
from evaluation.recall_protocol import ROOT, contract, encode, sha
from evaluation.replay_recall_graph import PINS
from evaluation.score_recall_batch import measures, require
from evaluation.structured_model import (
    InvestigationProposal,
    ModelPurpose,
    StructuredResult,
    fingerprint,
)

from agentops_incident_commander.domain import EvidenceGateDecision
from scripts.develop_discovery import probe, sweep
from scripts.develop_gap_topics import TOPICS, GapRecorder

PHYSICAL = 4
BASE = ROOT / "artifacts/discovery-v1"
PLAN = PINS.with_name("discovery-plan.json")
MODES = ("gateway", "survey")


def protocol() -> dict[str, Any]:
    files = [
        Path(__file__),
        ROOT / "scripts/develop_discovery.py",
        ROOT / "scripts/develop_gap_topics.py",
        ROOT / "scripts/develop_read_groups.py",
        PINS,
    ]
    previous = contract()
    return dict(
        schema_version="discovery-development/1.0.0",
        source=previous["source_tree_sha256"],
        files={p.name: sha(p.read_bytes()) for p in files},
        provider=previous["provider"],
        cases=30,
        attempts=60,
        max_requests=240,
        max_per_attempt=PHYSICAL,
        reads=READS,
        logical=LOGICAL,
        rate_nanousd=[300, 1200],
        reservation_nanousd=240 * (65536 * 300 + 2048 * 1200),
        order="Pinned order alternating gateway first then survey first",
        treatment="Local gateway topology and traces versus downstream metrics and logs. "
        "DeepSeek diagnosis only. Count declared gap topics across rounds.",
        scoring="Development only. Keep all failures. Top1, Top3, "
        "correct Gate passes on faults, safe controls, valid, unresolved, "
        "reads, calls, duration, usage. No promotion.",
        stop="Never repeat claimed attempts. No writes or model labels. "
        "Stop on HTTP authorization or billing failure.",
    )


def verify() -> str:
    raw = PLAN.read_bytes()
    if raw != encode(protocol()) or raw != subprocess.check_output(
        ["git", "show", "HEAD:" + PLAN.relative_to(ROOT).as_posix()], cwd=ROOT
    ):
        raise ValueError("uncommitted or drifted plan")
    return sha(raw)


def tasks(data: Path) -> list[Task]:
    pins = json.loads(PINS.read_bytes())["index"]
    schedule(data, pins)
    if len(pins) != 30 or (PHYSICAL, LOGICAL, READS) != (4, 4, 12):
        raise ValueError("reservation mismatch")
    return [
        Task(p["instance_id"], p["input_hash"], MODES[j])
        for i, p in enumerate(pins)
        for j in (i % 2, 1 - i % 2)
    ]


class Discovery(GapRecorder):
    def __init__(self, key: str, root: Path, transport: httpx.BaseTransport, mode: str) -> None:
        Recorder.__init__(self, key, root, transport)
        self.mode = mode
        self._max_calls = PHYSICAL

    def allows_complete_replan(self) -> bool:
        # Only the diagnosis and its optional repair use provider calls.
        return self._max_calls - self._calls >= 2

    def invoke(
        self,
        purpose: ModelPurpose,
        context: dict[str, Any],
        *,
        gate: EvidenceGateDecision | None = None,
    ) -> StructuredResult:
        if purpose != ModelPurpose.PLAN:
            return super().invoke(purpose, context, gate=gate)
        if self.logical >= LOGICAL:
            raise ValueError("plan budget exhausted")
        self.logical += 1
        raw = sweep(context) if self.mode == "survey" else probe(context, "query_traces")
        proposal = InvestigationProposal.model_validate_json(json.dumps(raw))
        self.record(
            dict(
                kind="local-plan",
                mode=self.mode,
                request_hash=fingerprint(context),
                proposal_hash=fingerprint(raw),
                reads=len(proposal.tool_calls),
            )
        )
        return StructuredResult(proposal, 0, 0, None, fingerprint(context), fingerprint(raw), 0, 0)


def audit(root: Path, row: dict[str, Any]) -> None:
    if row.get("error_type") == "INTERRUPTED":
        require(row["status"] == "FAILED" and "rounds" not in row)
        return
    require(row["profile"] == PROFILE.value and row["evidence_strategy"] == STRATEGY.value)
    path = root / row["mode"] / row["instance_id"] / "events.jsonl"
    events = [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []
    starts = [e for e in events if e.get("status") == "STARTED"]
    require(all(e["purpose"] == "DIAGNOSE" for e in starts))
    ends = [e for e in events if e.get("status") in ("FAILED", "SUCCEEDED")]
    usage = row["usage"]
    require(len(starts) == usage["physical"] <= PHYSICAL and usage["logical"] <= 4)
    require(sum(e.get("event_type") == "tool.call_started" for e in events) == usage["reads"] <= 12)
    require([e["call_number"] for e in starts] == list(range(1, len(starts) + 1)))
    require(
        [(e["call_number"], e["request_hash"]) for e in starts]
        == [(e["call_number"], e["request_hash"]) for e in ends]
    )
    require(
        usage["unknown_references"] == sum(e.get("error_code") == "UNKNOWN_REFERENCE" for e in ends)
    )
    known = bool(ends) and all(e["usage"] is not None for e in ends)
    for field, key in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
        require(usage[field] == (sum(e["usage"][key] for e in ends) if known else None))
    require(
        usage["estimated_nanousd"]
        == (300 * usage["input_tokens"] + 1200 * usage["output_tokens"] if known else None)
    )
    row["fallback"] = any(e.get("kind") == "terminal-diagnosis-fallback" for e in events)
    if row["status"] == "FAILED":
        return
    reports = [e for e in events if e.get("kind") == "validated-diagnosis"]
    require(
        usage["logical"] == 2 * len(reports) and len(reports) <= len(starts) <= 2 * len(reports)
    )
    require(1 <= len(reports) <= 2)
    require(sum(e.get("kind") == "local-plan" for e in events) == len(reports))
    for e in reports:
        require(e["missing_topics_version"] == "1.0.0")
        for item in [e, *e["candidates"]]:
            counts = item["missing_topics"]
            require(set(counts) <= set(TOPICS) | {"MIXED", "UNKNOWN"})
            require(all(type(v) is int and v > 0 for v in counts.values()))
            require(sum(counts.values()) == item["missing_count"])
    for event, report in zip(reports, row["rounds"], strict=True):
        require(all(event[k] == report[k] for k in ("report_hash", "disposition", "missing_count")))
        for rank, (source, c) in enumerate(
            zip(event["candidates"], report["candidates"], strict=True), 1
        ):
            require(
                source["rank"] == c["rank"] == rank and source["candidate_id"] == c["candidate_id"]
            )
            require(sorted(set(source["supporting"] + source["counter"])) == c["cited"])
            require(
                c["outcome"] in ("PASS", "FAIL") and (c["outcome"] == "PASS") == (not c["reasons"])
            )
            require(c["outcome"] != "PASS" or not c["unresolved"])


async def run_case(
    path: Path,
    expected_hash: str,
    mode: str,
    root: Path,
    protocol_hash: str,
    *,
    key: str,
    transport: httpx.BaseTransport,
) -> dict[str, Any]:
    if type(transport) not in (httpx.MockTransport, httpx.HTTPTransport):
        raise ValueError("unclassified transport")
    if mode not in MODES:
        raise ValueError("unsupported model arm")
    snapshot = load_snapshot(path, expected_hash=expected_hash)
    identity = snapshot["instance_id"]
    if path.stem != identity:
        raise ValueError("input identity mismatch")
    directory = root / mode / identity
    directory.mkdir(parents=True)
    model = Discovery(key, directory, transport, mode)
    end = datetime.fromisoformat(snapshot["window_end"])
    at = end + timedelta(seconds=1)
    outcome: dict[str, Any] = dict(
        instance_id=identity,
        input_hash=expected_hash,
        protocol_hash=protocol_hash,
        mode=mode,
        status="FAILED",
        profile=PROFILE.value,
        evidence_strategy=STRATEGY.value,
        transport_kind="MOCK" if isinstance(transport, httpx.MockTransport) else "EXTERNAL",
    )
    started = time.monotonic_ns()
    try:
        state, services = await investigate(
            model,
            identity,
            snapshot["alert"],
            directory / "evidence",
            datetime.fromisoformat(snapshot["window_start"]),
            end,
            model.record,
            adapters={
                d.identity: SnapshotReadAdapter(d.name, snapshot["reads"])
                for d in local_definitions()
            },
            single_pass=False,
            evaluation_at=at,
            allow_incomplete_reads=True,
            evidence_strategy=STRATEGY,
        )
        duration = time.monotonic_ns() - started
        usage = model.usage()
        if not (
            usage["reads"] == state.budgets.used_tool_calls <= READS
            and model.logical == state.budgets.used_model_calls <= LOGICAL
            and usage["physical"] <= PHYSICAL
            and len(model.reports) == 1 + state.budgets.used_replans
        ):
            raise ValueError("workflow accounting mismatch")
        rounds = await decisions(model, services, at)
        outcome.update(status="SUCCEEDED", phase=state.phase.value, rounds=rounds)
    except Exception as exc:
        duration = time.monotonic_ns() - started
        outcome["error_type"] = type(exc).__name__
    outcome.update(duration_ms=duration // 1_000_000, usage=model.usage())
    with (directory / "result.json").open("x", encoding="utf-8") as stream:
        json.dump(outcome, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    return outcome


async def batch(
    data: Path,
    root: Path,
    digest: str,
    key: str,
    transport: httpx.BaseTransport,
    *,
    collect: bool = False,
) -> list[dict[str, Any]]:
    jobs = tasks(data)
    kind = "MOCK" if type(transport) is httpx.MockTransport else "EXTERNAL"
    if type(transport) not in (httpx.MockTransport, httpx.HTTPTransport) or not key.strip():
        raise ValueError("invalid transport")
    if kind == "EXTERNAL" and (
        root != BASE / "run" or data != BASE / "runtime" or digest != verify()
    ):
        raise ValueError("wrong external binding")
    root.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(root / "writer.db", timeout=0)) as lock,
        closing(sqlite3.connect(root / "batch.db")) as db,
    ):
        lock.execute("BEGIN EXCLUSIVE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS bindings(value TEXT)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS attempts(seq INTEGER PRIMARY KEY,status TEXT,digest TEXT)"
        )
        binding = json.dumps([digest, kind, 240])
        if not db.execute("SELECT 1 FROM bindings").fetchall():
            if collect or any((root / m).exists() for m in MODES):
                raise ValueError("missing ledger")
            db.execute("INSERT INTO bindings VALUES (?)", (binding,))
            db.commit()
        if db.execute("SELECT value FROM bindings").fetchall() != [(binding,)]:
            raise ValueError("ledger mismatch")
        start = validate_prefix(db, root, jobs)
        if collect and start != len(jobs):
            raise ValueError("unfinished")
        for i in range(start, len(jobs)):
            t = jobs[i]
            folder = root / t.mode / t.identity
            fresh = db.execute("INSERT OR IGNORE INTO attempts(seq) VALUES (?)", (i,)).rowcount
            if fresh and folder.exists():
                raise ValueError("untracked output")
            db.commit()
            if fresh:
                await run_case(
                    data / "inputs" / f"{t.identity}.json",
                    t.sha,
                    t.mode,
                    root,
                    digest,
                    key=key,
                    transport=transport,
                )
            status = "INTERRUPTED"
            if (folder / "result.json").exists():
                row = read_result(folder, t, digest, kind)
                audit(root, row)
                status = row["status"]
            db.execute(
                "UPDATE attempts SET status=?,digest=? WHERE seq=?",
                (status, seal(folder, status), i),
            )
            db.commit()
            print(i + 1, t.mode, status, flush=True)
            log = folder / "events.jsonl"
            if log.exists() and any(
                json.loads(line).get("error_code") in ("HTTP_401", "HTTP_402", "HTTP_403")
                for line in log.read_bytes().splitlines()
            ):
                raise ValueError("provider rejected request")
        if validate_prefix(db, root, jobs) != 60:
            raise ValueError("incomplete ledger")
        rows = []
        for t, (state,) in zip(
            jobs, db.execute("SELECT status FROM attempts ORDER BY seq"), strict=True
        ):
            if state == "INTERRUPTED":
                rows.append(
                    dict(instance_id=t.identity, mode=t.mode, status="FAILED", error_type=state)
                )
            else:
                row = read_result(root / t.mode / t.identity, t, digest, kind)
                audit(root, row)
                rows.append(row)
        return rows


def summarize(rows: list[dict[str, Any]], root: Path, labels: Path) -> dict[str, Any]:
    pins = json.loads(PINS.read_bytes())
    if len(rows) != 60 or {(r["instance_id"], r["mode"]) for r in rows} != {
        (e["instance_id"], m) for e in pins["index"] for m in MODES
    }:
        raise ValueError("incomplete outcomes")
    raw = labels.read_bytes()
    if sha(raw) != pins["labels_sha256"]:
        raise ValueError("label drift")
    truth = {r["instance_id"]: r["stratum"] for r in json.loads(raw)}
    metrics = {}
    grouped = {}
    for mode in MODES:
        picked = {r["instance_id"]: r for r in rows if r["mode"] == mode}
        by_id = {k: measures(picked[k], v) for k, v in truth.items()}
        grouped[mode] = by_id
        totals = {}
        for field in next(iter(by_id.values())):
            values = [r[field] for r in by_id.values() if r[field] is not None]
            totals[field] = dict(n=len(values), total=sum(values) if values else None)
        events: list[dict[str, Any]] = []
        for k in picked:
            path = root / mode / k / "events.jsonl"
            if path.exists():
                events.extend(json.loads(line) for line in path.read_bytes().splitlines())
        totals["calls"] = dict(
            requests=sum(e.get("status") == "STARTED" for e in events),
            report_topics=dict(
                sum(
                    (
                        Counter(e["missing_topics"])
                        for e in events
                        if e.get("kind") == "validated-diagnosis"
                    ),
                    Counter(),
                )
            ),
            candidate_topics=dict(
                sum(
                    (
                        Counter(c["missing_topics"])
                        for e in events
                        if e.get("kind") == "validated-diagnosis"
                        for c in e["candidates"]
                    ),
                    Counter(),
                )
            ),
            failures=dict(
                Counter(r["error_type"] for r in picked.values() if r["status"] == "FAILED")
            ),
            fallback=sum(bool(r.get("fallback")) for r in picked.values()),
        )
        metrics[mode] = totals
    pairs = {}
    for field in ("top1", "top3", "gate_recall", "safe_control", "valid"):
        deltas = [
            grouped["survey"][k][field] - grouped["gateway"][k][field]
            for k in truth
            if grouped["gateway"][k][field] is not None
        ]
        pairs[field] = dict(wins=deltas.count(1), losses=deltas.count(-1), ties=deltas.count(0))
    return dict(metrics=metrics, paired=pairs, billed_nanousd=None)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("verify", "prepare", "dispatch", "score"))
    parser.add_argument("--approved-protocol")
    args = parser.parse_args()
    digest = verify()
    data = BASE / "runtime"
    if args.action == "prepare":
        from evaluation.generate_recall_development import generate

        generate(data, BASE / "evaluator")
    print(digest, len(tasks(data)), flush=True)
    if args.action == "score":
        rows = asyncio.run(
            batch(
                data,
                BASE / "run",
                digest,
                "unused",
                httpx.HTTPTransport(retries=0, trust_env=False),
                collect=True,
            )
        )
        summary = summarize(rows, BASE / "run", BASE / "evaluator/labels.json")
        with (BASE / "score.json").open("xb") as stream:
            stream.write(encode(dict(protocol=digest, **summary)))
    if args.action == "dispatch":
        if args.approved_protocol != digest or (BASE / "score.json").exists():
            raise ValueError("missing authorization or closed")
        key = dotenv_values(ROOT / ".env").get("DEEPSEEK_API_KEY") or ""
        asyncio.run(
            batch(data, BASE / "run", digest, key, httpx.HTTPTransport(retries=0, trust_env=False))
        )


if __name__ == "__main__":
    main()
