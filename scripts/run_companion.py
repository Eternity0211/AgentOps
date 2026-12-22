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
    PHYSICAL,
    PROFILE,
    READS,
    STRATEGY,
    Recorder,
    decisions,
)
from evaluation.recall_protocol import ROOT, contract, encode, sha
from evaluation.replay_recall_graph import PINS
from evaluation.score_recall_batch import audit, measures

from scripts.develop_companion_reads import CompanionRecorder, paired_order
from scripts.develop_read_groups import DevelopmentRecorder

BASE = ROOT / "artifacts/companion-v1"
PLAN = PINS.with_name("companion-plan.json")
MODES = ("baseline", "companion")


def protocol() -> dict[str, Any]:
    files = [
        Path(__file__),
        ROOT / "scripts/develop_companion_reads.py",
        ROOT / "scripts/develop_read_groups.py",
        PINS,
    ]
    previous = contract()
    return dict(
        schema_version="companion-development/1.0.0",
        source=previous["source_tree_sha256"],
        files={p.name: sha(p.read_bytes()) for p in files},
        provider=previous["provider"],
        cases=30,
        attempts=60,
        max_requests=360,
        max_per_attempt=PHYSICAL,
        reads=READS,
        logical=LOGICAL,
        rate_nanousd=[300, 1200],
        reservation_nanousd=360 * (65536 * 300 + 2048 * 1200),
        order="Pinned order alternating baseline first then companion first",
        treatment="Both use partitioned controlled graph. "
        "Companion adds initial same-service metrics or logs only.",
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
    if len(pins) != 30 or (PHYSICAL, LOGICAL, READS) != (6, 4, 12):
        raise ValueError("reservation mismatch")
    lookup = {p["instance_id"]: p["input_hash"] for p in pins}
    return [
        Task(k, lookup[k], MODES[int(cls is CompanionRecorder)])
        for k, cls in paired_order(list(lookup))
    ]


class Baseline(DevelopmentRecorder):
    def __init__(self, key: str, root: Path, transport: httpx.BaseTransport) -> None:
        Recorder.__init__(self, key, root, transport)


class Treatment(CompanionRecorder):
    def __init__(self, key: str, root: Path, transport: httpx.BaseTransport) -> None:
        Recorder.__init__(self, key, root, transport)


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
    model = (Baseline if mode == "baseline" else Treatment)(key, directory, transport)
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
        binding = json.dumps([digest, kind, 360])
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
            added=sum(
                e["added"]
                for e in events
                if e.get("decision") == "ADDED" and e.get("kind") == "companion-reads"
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
            grouped["companion"][k][field] - grouped["baseline"][k][field]
            for k in truth
            if grouped["baseline"][k][field] is not None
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
