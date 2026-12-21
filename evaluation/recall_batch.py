"""Ordered, label-blind multi-family batch execution for local filesystems."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx

from evaluation.observation_snapshot import load_snapshot
from evaluation.recall_model_arm import PHYSICAL, Arm, run_case
from evaluation.run_confirmation_v2 import RULES_QUERIES, run_rules_case

RULES = "rules-only"
SINGLE = "single-agent"
GRAPH = "controlled-graph"
ORDERS = (
    (RULES, SINGLE, GRAPH),
    (RULES, GRAPH, SINGLE),
    (SINGLE, RULES, GRAPH),
    (GRAPH, RULES, SINGLE),
    (SINGLE, GRAPH, RULES),
    (GRAPH, SINGLE, RULES),
)


@dataclass(frozen=True)
class Task:
    identity: str
    sha: str
    mode: str


def schedule(dataset: Path, index: list[dict[str, str]]) -> list[Task]:
    if not index or json.loads((dataset / "index.json").read_bytes()) != index:
        raise ValueError("index mismatch")
    tasks: list[Task] = []
    ids = set()
    hashes = set()
    for i, row in enumerate(index):
        identity, sha = row["instance_id"], row["input_hash"]
        if not re.fullmatch("instance-[a-f0-9]{16}", identity) or identity in ids or sha in hashes:
            raise ValueError("invalid or duplicate input")
        ids.add(identity)
        hashes.add(sha)
        snapshot = load_snapshot(dataset / "inputs" / f"{identity}.json", expected_hash=sha)
        if snapshot["instance_id"] != identity:
            raise ValueError("snapshot identity mismatch")
        tasks.extend(Task(identity, sha, mode) for mode in ORDERS[i % 6])
    return tasks


def seal(path: Path, status: str) -> str:
    if path.is_symlink() or status not in ("SUCCEEDED", "FAILED", "INTERRUPTED"):
        raise ValueError("invalid archive")
    digest = hashlib.sha256(status.encode() + b"\0")
    for file in sorted(path.rglob("*")):
        if file.is_symlink():
            raise ValueError("linked archive entry")
        if file.is_file():
            digest.update(file.relative_to(path).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def read_result(directory: Path, task: Task, protocol: str, kind: str) -> dict[str, Any]:
    data = json.loads((directory / "result.json").read_bytes())
    if task.mode == RULES:
        data = data["outcome"]
    elif data["transport_kind"] != kind:
        raise ValueError("transport mismatch")
    if (data["instance_id"], data["mode"], data["input_hash"], data["protocol_hash"]) != (
        task.identity,
        task.mode,
        task.sha,
        protocol,
    ) or data["status"] not in ("SUCCEEDED", "FAILED"):
        raise ValueError("unbound result")
    return dict(data)


def validate_prefix(db: sqlite3.Connection, root: Path, tasks: list[Task]) -> int:
    rows = db.execute("SELECT seq, status, digest FROM attempts ORDER BY seq").fetchall()
    if len(rows) > len(tasks):
        raise ValueError("invalid schedule length")
    for i, (seq, status, digest) in enumerate(rows):
        task = tasks[i]
        if seq != i or (not status and i != len(rows) - 1):
            raise ValueError("invalid attempt order")
        if status is None and digest is None:
            return i
        if not status or digest != seal(root / task.mode / task.identity, status):
            raise ValueError("changed arm archive")
    return len(rows)


async def execute(
    dataset: Path,
    root: Path,
    index: list[dict[str, str]],
    protocol: str,
    *,
    key: str,
    transport: httpx.BaseTransport,
    request_limit: int,
) -> None:
    if not re.fullmatch("[0-9a-f]{64}", protocol) or not key.strip():
        raise ValueError("invalid batch binding")
    if type(transport) not in (httpx.MockTransport, httpx.HTTPTransport):
        raise ValueError("unclassified transport")
    kind = "MOCK" if isinstance(transport, httpx.MockTransport) else "EXTERNAL"
    tasks = schedule(dataset, index)
    if request_limit != len(index) * 2 * PHYSICAL:
        raise ValueError("request reservation mismatch")
    binding = json.dumps([protocol, kind, request_limit, ORDERS, index], sort_keys=True)
    root.mkdir(parents=True, exist_ok=True)
    # OS releases the separate writer lock on process death. Each attempt
    # commits independently before dispatch, including during a long run.
    with closing(sqlite3.connect(root / "writer.db", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with closing(sqlite3.connect(root / "batch.db")) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE IF NOT EXISTS bindings (value TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts "
                "(seq INTEGER PRIMARY KEY, status TEXT, digest TEXT)"
            )
            current = db.execute("SELECT value FROM bindings").fetchall()
            if not current:
                if any((root / m).exists() for m in ORDERS[0]):
                    raise ValueError("untracked run")
                db.execute("INSERT INTO bindings VALUES (?)", (binding,))
                db.commit()
            elif current != [(binding,)]:
                raise ValueError("batch binding mismatch")
            start = validate_prefix(db, root, tasks)
            for i in range(start, len(tasks)):
                task = tasks[i]
                path = dataset / "inputs" / f"{task.identity}.json"
                directory = root / task.mode / task.identity
                fresh = db.execute("INSERT OR IGNORE INTO attempts(seq) VALUES (?)", (i,)).rowcount
                if fresh and directory.exists():
                    raise ValueError("untracked arm")
                db.commit()
                if fresh:
                    if task.mode == RULES:
                        run_rules_case(path, task.sha, root, protocol, list(RULES_QUERIES), 1000)
                    else:
                        await run_case(
                            path,
                            task.sha,
                            cast(Arm, task.mode),
                            root,
                            protocol,
                            key=key,
                            transport=transport,
                        )
                try:
                    result = read_result(directory, task, protocol, kind)
                    status = result["status"]
                except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
                    if fresh:
                        raise
                    status = "INTERRUPTED"
                db.execute(
                    "UPDATE attempts SET status=?,digest=? WHERE seq=?",
                    (status, seal(directory, status), i),
                )
                db.commit()


def collect(
    dataset: Path, root: Path, index: list[dict[str, str]], protocol: str, *, kind: str
) -> list[dict[str, Any]]:
    """Require a complete hash-checked schedule before evaluator labels are opened."""
    tasks = schedule(dataset, index)
    binding = json.dumps([protocol, kind, len(index) * 2 * PHYSICAL, ORDERS, index], sort_keys=True)
    with closing(
        sqlite3.connect((root / "batch.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("BEGIN")
        if db.execute("SELECT value FROM bindings").fetchall() != [(binding,)]:
            raise ValueError("batch binding mismatch")
        if validate_prefix(db, root, tasks) != len(tasks):
            raise ValueError("unfinished schedule")
        results = []
        for task, (status,) in zip(
            tasks, db.execute("SELECT status FROM attempts ORDER BY seq"), strict=True
        ):
            directory = root / task.mode / task.identity
            if status == "INTERRUPTED":
                results.append(
                    dict(
                        instance_id=task.identity,
                        mode=task.mode,
                        input_hash=task.sha,
                        protocol_hash=protocol,
                        status="FAILED",
                        error_type="INTERRUPTED",
                    )
                )
                continue
            result = read_result(directory, task, protocol, kind)
            if result["status"] != status:
                raise ValueError("attempt status mismatch")
            results.append(result)
        return results
