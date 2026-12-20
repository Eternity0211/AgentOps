"""One development-only normal/fault pair against the isolated local simulator."""

import argparse
import asyncio
import json
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from agentops_incident_commander.domain import (
    ActorId,
    CorrelationId,
    IncidentId,
    Principal,
    Role,
    TenantId,
    WorkflowRunId,
)
from agentops_incident_commander.faults import RUNTIME_DIRECTORY, STATE_FILENAME, clean, inject
from evaluation.collect_recall_memory import acquire, collect_memory_evidence
from evaluation.live_gateway import deployment_observation
from evaluation.memory_trace_adapter import MemoryTraceAdapter
from evaluation.resident_adapter import ResidentAdapter
from evaluation.resident_gate import ResidentRule, evaluate_resident
from evaluation.run_live_diagnosis import ENVIRONMENT, ROOT, wait_target


def _gateway() -> str:
    address = subprocess.run(
        ["docker", "compose", "--profile", "simulator", "port", "gateway", "8000"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout.strip()
    if address not in {"127.0.0.1:8080", "127.0.0.1:18080"}:
        raise RuntimeError("unrecognized simulator gateway binding")
    return "http://" + address


def _checkout(client: httpx.Client, sku: str) -> int:
    return client.post(
        "/v1/checkout",
        json={
            "order_id": "evaluation-" + uuid4().hex[:16],
            "items": [{"sku": sku, "quantity": 1}],
            "amount_minor": 500,
            "currency": "USD",
        },
    ).status_code


def _probe(
    root: Path,
    client: httpx.Client,
    resident: bool = False,
    requests: int = 6,
    rule: ResidentRule = ResidentRule.ORIGINAL,
) -> dict[str, Any]:
    incident = IncidentId("dev-" + uuid4().hex)
    directory = root / incident.value
    directory.mkdir()
    principal = Principal(
        ActorId("evaluation-operator"), TenantId("local-evaluation"), frozenset({Role.OPERATOR})
    )

    def journal(event: dict[str, Any]) -> None:
        with (directory / "audit.jsonl").open("a", encoding="utf8") as stream:
            print(json.dumps(event, default=str), file=stream, flush=True)

    workflow = WorkflowRunId("recall-" + uuid4().hex)
    correlation = CorrelationId("corr-" + uuid4().hex)
    scope = (directory, incident, principal, "order", workflow, correlation, journal)
    store = None
    if resident:
        store = asyncio.run(
            acquire(
                *scope,
                "query_metrics",
                ResidentAdapter(),
            )
        )
    start = datetime.now(UTC)
    statuses = [_checkout(client, f"dev-{i}") for i in range(requests)]
    # Tempo uses integer seconds. Include the final checkout and allow OTLP export.
    time.sleep(2)
    end = datetime.now(UTC)
    with (directory / "window.json").open("x", encoding="utf8") as window:
        json.dump(
            {"start": start.isoformat(), "end": end.isoformat(), "statuses": statuses}, window
        )
    if store is not None:
        store = asyncio.run(
            acquire(
                *scope,
                "query_metrics",
                ResidentAdapter(),
                store,
            )
        )
    time.sleep(30)
    if store is not None:
        store = asyncio.run(
            acquire(
                *scope,
                "query_traces",
                MemoryTraceAdapter("query_traces", start, end),
                store,
            )
        )
        decision = asyncio.run(evaluate_resident(store, principal, rule=rule))
        journal(
            {
                "kind": rule.value,
                "incident": incident.value,
                "workflow": workflow.value,
                "at": decision.evaluated_at.isoformat(),
                "outcome": decision.outcome.value,
                "reasons": [r.code.value for r in decision.reasons],
                "evidence_ids": [e.value for e in decision.evaluated_evidence_ids],
            }
        )
    else:
        decision = asyncio.run(
            collect_memory_evidence(directory, incident, principal, "order", start, end, journal)
        )
    return {
        "incident": incident.value,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "statuses": statuses,
        "outcome": decision.outcome.value,
        "reasons": [r.code.value for r in decision.reasons],
        "references": len(decision.evaluated_evidence_ids),
    }


def capture(
    root: Path,
    *,
    resident: bool = False,
    requests: int = 6,
    rule: ResidentRule = ResidentRule.ORIGINAL,
    fault_first: bool = False,
) -> dict[str, Any]:
    if type(requests) is not int or requests not in (5, 6):
        raise ValueError("invalid workload")
    if (ROOT / RUNTIME_DIRECTORY / STATE_FILENAME).exists() or deployment_observation("order").get(
        "version"
    ) != "1.0.0":
        raise RuntimeError("clean simulator baseline required")
    root.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, **ENVIRONMENT}
    run = "run-" + uuid4().hex[:12]
    report: dict[str, Any] = {
        "schema": "memory-development/1.3.0",
        "requests": requests,
        "fault_first": fault_first,
        "hypothesis": rule.value if resident else "memory-retention",
        "export_wait_seconds": 30,
        "run": run,
        "recovery_credit": False,
    }
    try:
        with httpx.Client(base_url=_gateway(), timeout=10, trust_env=False) as client:
            client.get("/healthz").raise_for_status()
            if not fault_first:
                report["control"] = _probe(root, client, resident, requests, rule)
            try:
                if inject("memory-leak", run_id=run, root=ROOT, environment=env) != 0:
                    raise RuntimeError("injection failed")
                wait_target("order", env)
                if deployment_observation("order").get("version") != "2.0.0":
                    raise RuntimeError("fault version unavailable")
                report["fault"] = _probe(root, client, resident, requests, rule)
            finally:
                report["cleanup_exit"] = clean(run_id=run, root=ROOT, environment=env)
                if report["cleanup_exit"] != 0:
                    raise RuntimeError("cleanup failed")
                wait_target("order", env)
                report["restored_version"] = deployment_observation("order").get("version")
                report["after_cleanup"] = _checkout(client, "dev-clean")
                if report["restored_version"] != "1.0.0" or report["after_cleanup"] != 200:
                    raise RuntimeError("baseline restoration failed")
            if fault_first:
                report["control"] = _probe(root, client, resident, requests, rule)
    except Exception as exc:
        report["failure"] = type(exc).__name__
        raise
    finally:
        with (root / "summary.json").open("x", encoding="utf8") as stream:
            json.dump(report, stream, indent=2)
    return report


if __name__ == "__main__":
    output = ROOT / "artifacts" / "recall-dev" / uuid4().hex
    print(output, flush=True)
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resident", action="store_true")
    mode.add_argument("--continuous", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            capture(
                output,
                resident=args.resident or args.continuous,
                rule=ResidentRule.CONTINUOUS if args.continuous else ResidentRule.ORIGINAL,
            )
        )
    )
