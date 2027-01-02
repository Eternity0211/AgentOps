"""Development-only evidence admission for independent pool readings and checkout traces."""

import argparse
import asyncio
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from evaluation.collect_recall_memory import acquire
from evaluation.live_gateway import VERSION, LocalReadAdapter
from evaluation.recall_telemetry import nanos

from agentops_incident_commander.application import ToolAdapterContext
from agentops_incident_commander.domain import (
    CorrelationId,
    EvidenceGateRules,
    IncidentId,
    RootCauseEvidenceClaim,
    WorkflowRunId,
)
from scripts.capture_pg_checkout import SAMPLED, SAMPLER, TRIAL, capture
from scripts.capture_pg_phases import PROBE, SOURCE, digest
from scripts.develop_checkout_chain import identifier
from scripts.pg_phase_probe import CASES
from scripts.replay_checkout_gate import PRINCIPAL, decide
from scripts.replay_pg_checkout import project
from scripts.replay_pg_phases import classify
from scripts.verify_common_checkout import PUBLIC, restore, verified_rows

OUTPUT = PUBLIC.with_name("pool-wait-gate.json")
PLAN = (("order", "traces", "save-phase/1.0.0"), ("order", "metrics", "pool-samples/1.0.0"))
Row = dict[str, Any]


def observations(name: str, index: Row) -> tuple[Row, list[Row]]:
    key = index["ids"][name]
    detail = json.loads((SAMPLED / (name + ".json")).read_bytes())
    phase = project(detail, key, index["status"][name])
    (span,) = [
        s
        for b in detail["batches"]
        for scope in b["scopeSpans"]
        for s in scope["spans"]
        if s["name"] == "postgres.save_order"
    ]
    phase.update(
        trace_id=key,
        span_id=identifier(span["spanId"], 8).hex(),
        start=int(span["startTimeUnixNano"]),
        end=int(span["endTimeUnixNano"]),
    )
    return phase, json.loads((SAMPLED / (name + ".samples.json")).read_bytes())


class Snapshot(LocalReadAdapter):
    def __init__(self, i: int, rows: list[Row], start: datetime, end: datetime):
        _, source, self.policy = PLAN[i]
        super().__init__("query_" + source, start, end)
        self.rows = rows

    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if arguments != {"service": "order"}:
            raise ValueError("invalid scope")
        summary = json.dumps(self.rows, sort_keys=True)
        spec = dict(
            tool=self.tool,
            service="order",
            version=VERSION.value,
            summary_policy=self.policy,
            window_start=self.start.isoformat(),
            window_end=self.end.isoformat(),
            complete_window=False,
            dropped_records=0,
            summary_sha256=hashlib.sha256(summary.encode()).hexdigest(),
        )
        return dict(
            source=self.tool.removeprefix("query_"),
            records_seen=len(self.rows),
            complete_window=False,
            summary=summary,
            provenance=json.dumps(spec, sort_keys=True),
        )


async def admit(name: str, index: Row) -> None:
    phase, samples = observations(name, index)
    start = datetime.fromtimestamp(phase["start"] // 10**9, tz=UTC)
    end = datetime.fromtimestamp(phase["end"] // 10**9 + 1, tz=UTC)
    if end > datetime.now(UTC):
        raise ValueError("future window")
    root = SAMPLED / name
    root.mkdir()

    def journal(event: Row) -> None:
        with (root / "audit.jsonl").open("a", encoding="utf8") as out:
            print(json.dumps(event), file=out)

    key = uuid4().hex
    store = None
    for i, rows in enumerate(([phase], samples)):
        adapter = Snapshot(i, rows, start, end)
        store = await acquire(
            root,
            IncidentId("dev-" + key),
            PRINCIPAL,
            "order",
            WorkflowRunId("wf-" + key),
            CorrelationId("corr-" + key),
            journal,
            adapter.tool,
            adapter,
            store,
        )


def supported(phase: Row, samples: list[Row]) -> bool:
    if (
        classify(phase) != "pool_wait_timeout"
        or phase.get("inserted") is not False
        or phase.get("classification") != "pool_wait_timeout"
        or any(type(phase.get(k)) is not int for k in ("start", "end"))
        or any(not isinstance(phase.get(k), str) or not phase[k] for k in ("trace_id", "span_id"))
        or len(samples) != 3
    ):
        return False
    previous = phase["start"]
    for point in samples:
        if not (
            all(type(point.get(k)) is int for k in ("sample_ns", "size", "capacity", "idle"))
            and point.get("trace_id") == phase["trace_id"]
            and point.get("span_id") == phase["span_id"]
            and previous < point["sample_ns"] < phase["end"]
            and point["size"] == point["capacity"] == phase["capacity"]
            and point["idle"] == 0
        ):
            return False
        previous = point["sample_ns"]
    return bool(previous - samples[0]["sample_ns"] >= 250_000_000)


async def replay() -> Row:
    index = json.loads((SAMPLED / "index.json").read_bytes())
    if (
        index["hashes"] != {p.name: digest(p) for p in (PROBE, TRIAL, SOURCE, SAMPLER)}
        or index["absent"] != dict.fromkeys(CASES, True)
        or len(set(index["ids"].values())) != 4
    ):
        raise ValueError("unverified checkout capture")
    results = {}
    for name in CASES:
        root = SAMPLED / name
        store = restore(root, count=2)
        traces, points = verified_rows(store, PLAN)
        (phase,) = traces
        if (phase, points) != observations(name, index):
            raise ValueError("archive mismatch")
        records = list(store.records.values())
        if not all(
            nanos(r.observed_from) <= phase["start"] < phase["end"] <= nanos(r.observed_to)
            for r in records
        ):
            raise ValueError("unbound observation")
        at = max(r.collected_at for r in records)
        refs = tuple(store.records)
        claim = RootCauseEvidenceClaim(
            store.incident,
            "pool-wait-timeout",
            refs,
            missing_evidence=() if supported(phase, points) else ("No corroborated wait timeout",),
        )
        decision = await decide(store, claim, at)
        controls = {}
        if supported(phase, points):
            for label, subset in (("trace_only", refs[:1]), ("metrics_only", refs[1:])):
                controls[label] = await decide(
                    store, RootCauseEvidenceClaim(store.incident, "pool-wait-timeout", subset), at
                )
            controls["unresolved_counter"] = await decide(
                store,
                RootCauseEvidenceClaim(
                    store.incident, "pool-wait-timeout", refs[:1], counter_evidence_ids=refs[1:]
                ),
                at,
            )
            stale = (
                max(r.observed_to for r in records)
                + EvidenceGateRules().maximum_evidence_age
                + timedelta(microseconds=1)
            )
            if not at < stale < min(r.expires_at for r in records):
                raise ValueError("no stale-only interval")
            controls["stale"] = await decide(store, claim, stale)
            controls["expired"] = await decide(store, claim, max(r.expires_at for r in records))
        results[name] = dict(
            phase=phase["classification"],
            samples=len(points),
            idle=[r["idle"] for r in points],
            decision=decision,
            handoff_required=decision["outcome"] != "PASS" or not supported(phase, points),
            controls=controls,
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
            },
        )
    return dict(schema_version="pool-wait-gate/1.0.0", results=results)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture-local", action="store_true")
    if parser.parse_args().capture_local:
        capture(sampled=True)
        index = json.loads((SAMPLED / "index.json").read_bytes())
        for name in CASES:
            await admit(name, index)
    encoded = (json.dumps(await replay(), sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("pool replay drift")
        print("Verified pool wait gate")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)


if __name__ == "__main__":
    asyncio.run(main())
