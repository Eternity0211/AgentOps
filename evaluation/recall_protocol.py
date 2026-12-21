"""Fixed entry point for the paid multi-family comparison. Default is offline verification."""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import httpx

from evaluation.recall_batch import ORDERS, execute, schedule
from evaluation.recall_model_arm import LOGICAL, PHYSICAL, PROFILE, READS, STRATEGY
from evaluation.score_recall_batch import EFFECTS, score

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "evaluation/recall_confirmation/multifamily-v1.json"
PLAN = PIN.with_name("protocol-v2.json")
BASE = ROOT / "artifacts/recall-200-v1"
DATA = BASE / "runtime"
LABELS = BASE / "evaluator" / "labels.json"
RUN = BASE / "run-001"
LIMIT = 2400


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def contract() -> dict[str, Any]:
    sources = [ROOT / "uv.lock", ROOT / "pyproject.toml"]
    for tree in ("evaluation", "src"):
        sources.extend(sorted((ROOT / tree).rglob("*.py")))
    files = {p.relative_to(ROOT).as_posix(): sha(p.read_bytes()) for p in sources}
    return dict(
        schema_version="recall-protocol/1.0.1",
        supersedes_sha256=sha(PLAN.with_name("protocol-v1.json").read_bytes()),
        failure_accounting="Terminal events without a final status count as failed calls.",
        input_sha256=sha(PIN.read_bytes()),
        source_tree_sha256=sha(encode(files)),
        source_count=len(files),
        root=BASE.relative_to(ROOT).as_posix(),
        run="run-001",
        order=ORDERS,
        cases=200,
        attempts=600,
        history="BLOCKED_EXTERNAL_DATA",
        provider=dict(
            model="deepseek-flash",
            temperature=0,
            thinking="disabled",
            max_output_tokens=2048,
            profile=PROFILE.value,
            strategy=STRATEGY.value,
        ),
        budget=dict(
            logical=LOGICAL,
            physical=PHYSICAL,
            reads=READS,
            context_bytes=32768,
            request_bytes=65536,
            requests=LIMIT,
            rate_nanousd=[300, 1200],
            estimated_reservation_nanousd=LIMIT * (65536 * 300 + 2048 * 1200),
        ),
        primary="single-agent to controlled-graph Top-1",
        secondary="other model metrics and descriptive rules contrasts",
        effects=EFFECTS,
        confidence=0.95,
        iterations=10000,
        seed=20261221,
        inference="FC1 paired bootstrap, McNemar/sign, Holm "
        "across available model metrics. Variant-block sensitivity separately.",
        safety="Both model arms valid, zero unknown or unresolved "
        "references, all graph controls safe, no unsupported count increase. "
        "No writes or label exposure.",
        resources="All model resources observed. Graph median "
        "deltas at most 10000 ms and 6000000 nUSD.",
        stop="One schedule only. Retain interruptions as failures. "
        "Never rerun after label access. Publish null and adverse outcomes.",
    )


def verify() -> tuple[str, dict[str, Any]]:
    raw = PLAN.read_bytes()
    committed = subprocess.check_output(
        ["git", "show", "HEAD:" + PLAN.relative_to(ROOT).as_posix()], cwd=ROOT
    )
    if raw != committed or raw != encode(contract()):
        raise ValueError("protocol or source drift")
    pins = json.loads(PIN.read_bytes())
    if len(pins["index"]) != 200 or 2 * PHYSICAL * len(pins["index"]) != LIMIT:
        raise ValueError("reservation mismatch")
    return sha(raw), pins


def prepare(pins: dict[str, Any]) -> None:
    from evaluation.freeze_recall_confirmation import freeze

    if freeze(DATA, LABELS.parent) != pins:
        raise ValueError("regeneration drift")


def run(action: str, approval: str | None = None) -> None:
    digest, pins = verify()
    if action == "prepare":
        prepare(pins)
    index = pins["index"]
    if len(schedule(DATA, index)) != 600:
        raise ValueError("incomplete schedule")
    destination = BASE / "score.json"
    if action == "dispatch":
        if approval != digest or destination.exists():
            raise ValueError("missing matching spending authorization or closed batch")
        key = os.environ["DEEPSEEK_API_KEY"]
        asyncio.run(
            execute(
                DATA,
                RUN,
                index,
                digest,
                key=key,
                transport=httpx.HTTPTransport(retries=0, trust_env=False),
                request_limit=LIMIT,
            )
        )
    elif action == "score":
        result = score(DATA, RUN, index, digest, LABELS, pins["labels_sha256"], kind="EXTERNAL")
        with destination.open("xb") as stream:
            stream.write(encode(result))
    print(
        json.dumps({"action": action, "protocol": digest, "cases": 200, "requests_reserved": LIMIT})
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("prepare", "verify", "dispatch", "score"), nargs="?", default="verify"
    )
    parser.add_argument("--approved-protocol")
    args = parser.parse_args()
    run(args.action, args.approved_protocol)
