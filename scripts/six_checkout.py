"""One label-free, development-only checkout decision over eleven gateway reads."""

import argparse
import asyncio
import hashlib
import json
import math
import subprocess
from copy import copy
from datetime import timedelta
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence

from agentops_incident_commander.domain import EvidenceGateRules
from scripts import database_checkout, early_checkout, linked_payment
from scripts.common_checkout_gate import proposal, result, sufficient
from scripts.database_checkout import PLAN
from scripts.payment_controls import path
from scripts.replay_blinded_routing import MEMORY, REDIS, isolated
from scripts.replay_checkout_gate import decide
from scripts.structured_hypothesis import parse
from scripts.verify_common_checkout import PUBLIC, inspect_rows, restore, verified_rows

OUTPUT = PUBLIC.with_name("six-checkout.json")
VIEW = (*PLAN[:8], PLAN[-1])
Row = dict[str, Any]


def save_path(rows: list[Row], metrics: list[Row], events: list[Row]) -> str:
    ids = {t["trace_id"] for t in rows}
    if len(rows) != 6 or len(ids) != 6:
        return "conflict"
    if any(e["kind"] == "ready" and e["trace_id"] in ids for e in events):
        return "conflict"
    active = [m for m in metrics if m["operation"] == "save_order" and m["increase"] != 0]
    saves = [e for e in events if e["kind"] != "ready"]
    if all("save" not in t for t in rows):
        return "absent" if not active and not saves else "conflict"
    if not all(t.get("save") for t in rows):
        return "conflict"
    if all(t["save"]["error"] is True for t in rows):
        return "failed"
    if (
        len(saves) != 6
        or len(active) != 1
        or active[0]["result"] != "ok"
        or not active[0]["increase"] >= 1
        or active[0]["dependency"] != "postgres"
    ):
        return "conflict"
    by_id = {e["trace_id"]: e for e in saves}
    for t in rows:
        event = by_id.get(t["trace_id"])
        save = t["save"]
        if not (
            event
            and event["kind"] == "save_order"
            and event["result"] == "ok"
            and event["span_id"] == t["order_span"]
            and save["error"] is False
            and t["http"] == dict(gateway=200, order=200, inventory=200, payment=200)
            and t["client_end"]
            <= save["start"]
            <= save["end"]
            <= event["event_ns"]
            <= t["order_end"]
        ):
            return "conflict"
    return "completed"


def reservations(rows: list[Row], metrics: list[Row], logs: list[Row]) -> bool:
    """Successful reservation events have timestamps but no trace identifiers."""
    if len(rows) != 6 or len({t["trace_id"] for t in rows}) != 6:
        return False
    statuses = {t["http"].get("inventory") for t in rows}
    active = [m for m in metrics if m["operation"] == "reserve_inventory" and m["increase"] != 0]
    events = [e for e in logs if e["operation"] == "reserve_inventory"]
    if statuses == {None}:
        return not active and not events
    if statuses not in ({200}, {503}) or len(active) != 1 or len(events) != 6:
        return False
    outcome = "ok" if statuses == {200} else "error"
    metric = active[0]
    if not (
        metric["dependency"] == "redis"
        and metric["result"] == outcome
        and math.isfinite(metric["increase"])
        and metric["increase"] >= 1
    ):
        return False
    matched = set()
    for event in events:
        matches = [t for t in rows if t["redis_end"] <= event["event_ns"] <= t["inventory_end"]]
        if len(matches) != 1 or event["dependency"] != "redis" or event["result"] != outcome:
            return False
        trace = matches[0]
        if outcome == "error" and (
            event.get("trace_id") != trace["trace_id"]
            or event.get("span_id") != trace["inventory_span"]
        ):
            return False
        matched.add(trace["trace_id"])
    return len(matched) == 6


async def review(store: ExperimentEvidence) -> Row:
    if len(store.records) != len(PLAN):
        return result(store, "incomplete_read_plan")
    try:
        return await _review(store)
    except (ValueError, KeyError, IndexError, TypeError):
        return result(store, "invalid_or_unbound_evidence")


async def _review(store: ExperimentEvidence) -> Row:
    data = verified_rows(store, PLAN)
    records = list(store.records.values())
    trace = records[-1]
    at = trace.collected_at
    for i, r in enumerate(records):
        if r.is_expired(at=at) or at - r.observed_to > EvidenceGateRules().maximum_evidence_age:
            return result(store, "outdated_context")
        if 2 <= i < 10 and (
            r.observed_from != trace.observed_from
            or r.observed_to != trace.observed_to + timedelta(seconds=20 if i % 2 == 0 else 0)
        ):
            return result(store, "unbound_read")
    rows = data[-1]
    if not reservations(rows, data[2], data[3]):
        return result(store, "inconsistent_reservations")
    save = save_path(rows, data[8], data[9])
    if save == "failed":
        return dict(branch="database", **await database_checkout.review(store))
    branch = path(rows, data[6], data[7])
    if save == "conflict" or (branch == "memory" and save != "completed"):
        return result(store, "competing_or_unresolved_save")
    # Reuse the original evidence and storage after checking both database reads.
    view = copy(store)
    view.records = {r.id: r for r in (*records[:8], trace)}
    if branch == "early":
        return dict(branch=branch, **await early_checkout.evaluate(view, plan=VIEW))
    if branch == "payment":
        payment = await linked_payment.review(view, plan=VIEW)
        if payment["observation"] == "all_http_200" and payment["matched"] and save == "completed":
            return result(store, "no_observed_checkout_failure")
        return dict(branch=branch, observation=payment["observation"], **payment["decision"])
    if branch in ("inventory", "memory"):
        packet, _ = inspect_rows(view, [*data[:8], rows])
        try:
            choice = isolated(packet)
        except (subprocess.SubprocessError, OSError):
            return result(store, "selector_unavailable")
        expected = MEMORY if branch == "memory" else REDIS
        if choice == expected.mechanism and sufficient(packet, choice):
            report = parse(proposal(view, choice)).report()
            gate = await decide(
                store, report.evidence_gate_claim(report.candidates[0].candidate_id), at
            )
            return dict(
                branch=branch,
                observation=choice,
                **result(store, "" if gate["outcome"] == "PASS" else "gate_refused", report, gate),
            )
    return dict(branch=branch, **result(store, "insufficient_or_competing_signals"))


async def replay(base: Path) -> Row:
    seen: set[str] = set()
    results = {}
    for root in sorted(p for p in base.iterdir() if p.is_dir()):
        store = restore(root, count=11)
        rows = verified_rows(store, PLAN)[-1]
        ids = {
            store.incident.value,
            store.workflow.value,
            *(r.value for r in store.records),
            *(t["trace_id"] for t in rows),
        }
        if len(rows) != 6 or len(ids) != 19 or seen.intersection(ids):
            raise ValueError("incomplete or reused checkout")
        seen.update(ids)
        decision = await review(store)
        results[root.name] = dict(
            decision=decision,
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    if set(results) != {
        "baseline",
        "http-500",
        "redis-timeout",
        "memory-leak",
        "bad-configuration",
        "downstream-latency",
        "db-pool-exhaustion",
    }:
        raise ValueError("incomplete schedule")
    return dict(schema_version="six-checkout/1.0.0", reads_per_window=len(PLAN), windows=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("six checkout replay drift")
        print("Verified six checkout families")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
