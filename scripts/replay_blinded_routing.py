"""Compare two structured hypothesis routes on reused, pinned development captures."""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.recall_memory_gate import chronological
from evaluation.recall_telemetry import trace_samples
from evaluation.resident_adapter import Resident
from evaluation.score_resident_cohort import replay as verify_archive

from agentops_incident_commander.domain import validate_evidence_content
from agentops_incident_commander.workflows.diagnosis import (
    DiagnosisDisposition,
    DiagnosisReport,
    diagnosis_report_fingerprint,
)
from scripts import check_retention_reports as mem
from scripts import replay_reservation_gate as redis
from scripts.replay_checkout_gate import PRINCIPAL
from scripts.select_observations import Signals
from scripts.structured_hypothesis import Reservation, Retention, bound, parse, review

OUTPUT = mem.INPUT.with_name("blinded-routing.json")
SELECTOR = Path(__file__).with_name("select_observations.py")
Row = dict[str, Any]
REDIS = Reservation(service="inventory", mechanism="redis-timeout")
MEMORY = Retention(service="order", mechanism="continuous-retention")


def project(store: ExperimentEvidence, at: datetime) -> Signals:
    if len(store.records) != 3:
        return Signals()
    payloads = []
    for e in store.records.values():
        if e.is_expired(at=at) or e.collected_at > at:
            return Signals()
        artifact = store.storage.retrieve(
            e.artifact_id, incident_id=store.incident, principal=PRINCIPAL, at=at
        )
        validate_evidence_content(e, artifact, at=at)
        payloads.append(artifact.content)
    if bound(store, REDIS, at):
        events = json.loads(json.loads(payloads[-1])["summary"])
        if not isinstance(events, list) or not set(events) <= {
            "redis_timeout",
            "reservation_conflict",
        }:
            return Signals()
        return Signals(
            timeout_count=events.count("redis_timeout"),
            conflict_count=events.count("reservation_conflict"),
        )
    if not bound(store, MEMORY, at):
        return Signals()
    first, last = [
        Resident.model_validate(json.loads(json.loads(p)["summary"])[0]) for p in payloads[:2]
    ]
    if first.identity != last.identity:
        return Signals()
    trace = list(store.records.values())[-1]
    try:
        samples = trace_samples(trace, payloads[-1], "order")
    except (ValueError, TypeError, KeyError):
        return Signals()
    end = samples[-1].observed_at_unix_nano
    return Signals(
        trace_points=len(samples),
        retained_growth=max(0, samples[-1].retained_bytes - samples[0].retained_bytes),
        process_growth=max(0, last.anonymous_bytes - first.anonymous_bytes),
        continuous=chronological(samples, end, end)
        and all(
            b.release_count == a.release_count
            and b.allocation_count == a.allocation_count + 1
            and b.retained_bytes > a.retained_bytes
            for a, b in pairwise(samples)
        ),
    )


def isolated(signals: Signals) -> str:
    with TemporaryDirectory() as cwd:
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(SELECTOR.resolve())],
            input=json.dumps(asdict(signals)),
            text=True,
            capture_output=True,
            timeout=10,
            check=True,
            cwd=cwd,
            env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
        )
    return result.stdout.strip()


async def route(store: ExperimentEvidence, at: datetime) -> Row:
    signals = project(store, at)
    gate = None
    refusals = []
    try:
        choice = isolated(signals)
    except (subprocess.SubprocessError, OSError):
        choice = "handoff"
        refusals.append("selector_unavailable")
    if choice not in ("handoff", REDIS.mechanism, MEMORY.mechanism):
        choice = "handoff"
        refusals.append("invalid_selection")
    scope = next((h for h in (REDIS, MEMORY) if h.mechanism == choice), None)
    if scope:
        raw = json.dumps(
            dict(
                schema_version="structured-hypothesis/1.0.0",
                incident_id=store.incident.value,
                hypothesis=scope.model_dump(),
                supporting_evidence_ids=[ref.value for ref in store.records],
                counter_evidence_ids=[],
                counter_evidence_treatment="NOT_APPLICABLE",
                counter_evidence_explanation=None,
                missing_evidence=[],
                report_gaps=[],
                confidence_basis_points=0,
                uncertainty="Restricted to the observed interval",
                explanation="Development hypothesis requires independent evidence review",
            )
        ).encode()
        decision = await review(store, raw, at)
        gate = decision["gate"]
        refusals = decision["refusals"]
    if gate and gate["outcome"] == "PASS":
        report = parse(raw).report()
    else:
        report = DiagnosisReport(
            schema_version="1.0.0",
            incident_id=store.incident.value,
            disposition=DiagnosisDisposition.HUMAN_HANDOFF,
            missing_evidence=("No uniquely supported diagnosis",),
            explanation="Manual review required",
        )
    return dict(
        input_sha256=hashlib.sha256(
            json.dumps(asdict(signals), sort_keys=True).encode()
        ).hexdigest(),
        choice=choice,
        disposition=report.disposition.value,
        report_sha256=diagnosis_report_fingerprint(report).value,
        refusals=refusals,
        gate=gate,
    )


async def replay(memory: Path, reservations: Path) -> Row:
    if await verify_archive(memory) != json.loads(mem.INPUT.read_bytes()):
        raise ValueError("memory archive drift")
    pinned = json.loads(redis.PUBLIC.read_bytes())
    results = {}
    for name in redis.WINDOWS:
        store, at, _ = redis.restore(
            reservations / name, redis.interval(name), pinned["windows"][name]["sha256"]
        )
        results[name] = await route(store, at)
    pairs = []
    for index in range(1, 5):
        directory = memory / f"pair-{index}"
        summary = json.loads((directory / "summary.json").read_bytes())
        pair = {}
        for arm in ("control", "fault"):
            store, at = mem.restore(directory / summary[arm]["incident"])
            pair[arm] = await route(store, at)
        pairs.append(pair)
    return dict(
        schema_version="blind-route/1.0.0",
        selector_sha256=hashlib.sha256(SELECTOR.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        reservations=results,
        memory=pairs,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("memory", type=Path)
    parser.add_argument("reservations", type=Path)
    args = parser.parse_args()
    encoded = (
        json.dumps(asyncio.run(replay(args.memory, args.reservations)), sort_keys=True, indent=2)
        + "\n"
    ).encode()
    if OUTPUT.exists():
        if encoded != OUTPUT.read_bytes():
            raise ValueError("blinded route drift")
        print("Verified blinded routing")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
