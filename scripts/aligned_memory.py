"""Compare post-checkout anonymous RSS with retention samples, without recovery authority."""

import argparse
import hashlib
import json
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

from evaluation.recall_telemetry import nanos
from evaluation.resident_adapter import Resident

from scripts.payment_links import linked
from scripts.payment_observations import inventory_clear
from scripts.select_observations import select
from scripts.verify_common_checkout import NINE, PUBLIC, restore, retention_signals, verified_rows

OUTPUT = PUBLIC.with_name("aligned-memory.json")
PLAN = (*NINE[:1] * 6, *NINE)
PROBE = Path(__file__).with_name("measure_allocator.py")
Row = dict[str, Any]


def compare(rows: list[Row], limit: int, reference: str | None = None) -> Row:
    if len(rows) != 6:
        raise ValueError("six observations required")
    for i, r in enumerate(rows):
        bound = rows[i + 1]["start"] if i < 5 else limit
        if not (
            0 < r["start"] <= r["end"] <= r["sample_start"] <= r["sample_end"] < bound
            and r["anonymous_bytes"] > 0
        ):
            raise ValueError("RSS outside request gap")
    delta = rows[-1]["anonymous_bytes"] - rows[0]["anonymous_bytes"]
    packet = retention_signals(
        [dict(order_end=r["end"], memory=r["memory"]) for r in rows],
        delta,
        reference or hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
    )
    return dict(
        choice=select(packet),
        continuous=packet.continuous,
        retained_growth=packet.retained_growth,
        process_delta=delta,
    )


def live(root: Path) -> Row:
    store = restore(root, count=15)
    data = verified_rows(store, PLAN)
    records = list(store.records.values())
    if any(len(d) != 1 for d in data[:8]):
        raise ValueError("expected one RSS sample per read")
    samples = [Resident.model_validate(d[0]) for d in data[:8]]
    if len({s.identity for s in samples}) != 1:
        raise ValueError("order process changed")
    trace = records[-1]
    left, right = trace.observed_from, trace.observed_to
    end = right + timedelta(seconds=20)
    if not (
        records[0].observed_to <= left < right <= records[7].observed_from
        and records[7].observed_to - records[0].observed_from <= timedelta(seconds=30)
        and all(
            r.observed_from == left and r.observed_to == (end if i % 2 == 0 else right)
            for i, r in enumerate(records[8:14])
        )
    ):
        raise ValueError("unbound collection window")
    traces = sorted(data[-1], key=lambda t: t["order_start"])
    if not (
        inventory_clear(data[8], data[9])
        and sum(e["operation"] == "reserve_inventory" and e["result"] == "ok" for e in data[9]) == 6
        and not data[10]
        and not data[11]
        and linked(traces, data[12], data[13], nanos(end))
        and all(
            t["http"] == dict(gateway=200, order=200, inventory=200, payment=200)
            and not t["transport"]
            and not t["redis_status"]
            and t["redis_error"] is None
            and nanos(left)
            <= t["order_start"]
            <= t["inventory_end"]
            <= t["payment_start"]
            <= t["payment_end"]
            <= t["client_end"]
            <= t["order_end"]
            for t in traces
        )
    ):
        raise ValueError("incomplete or competing checkout evidence")
    rows = [
        dict(
            start=t["order_start"],
            end=t["order_end"],
            memory=t["memory"],
            sample_start=nanos(records[i].observed_from),
            sample_end=nanos(records[i].observed_to),
            anonymous_bytes=samples[i].anonymous_bytes,
        )
        for i, t in enumerate(traces, 1)
    ]
    comparison = compare(rows, nanos(right), trace.id.value)
    outer = samples[-1].anonymous_bytes - samples[0].anonymous_bytes
    return dict(
        **comparison,
        outer_delta=outer,
        outer_choice=select(retention_signals(traces, outer, trace.id.value)),
        rss=[r["anonymous_bytes"] for r in rows],
        retained=[r["memory"].get("retained_bytes") for r in rows],
        probe_start_lag_ns=[r["sample_start"] - r["end"] for r in rows],
        probe_end_lag_ns=[r["sample_end"] - r["end"] for r in rows],
        hashes={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [root / "audit.jsonl", *root.glob("evidence-records*.json")]
        },
    )


def measure() -> Row:
    image = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", "agentops-simulator:local"],
        timeout=10,
        text=True,
    ).strip()
    cases = {}
    for case in ("growth", "release", "rebound"):
        cases[case] = json.loads(
            subprocess.check_output(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--memory",
                    "256m",
                    "--entrypoint",
                    "python",
                    "-i",
                    image,
                    "-",
                    case,
                ],
                input=PROBE.read_bytes(),
                timeout=30,
            )
        )
    return dict(image=image, cases=cases)


def report(base: Path, archive: Row) -> Row:
    if set(archive["cases"]) != {"growth", "release", "rebound"}:
        raise ValueError("missing allocator controls")
    return dict(
        schema_version="aligned-memory/1.0.0",
        probe_sha256=hashlib.sha256(PROBE.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        archive=archive,
        controls={name: compare(rows, 2**63 - 1) for name, rows in archive["cases"].items()},
        windows={name: live(base / name) for name in ("baseline", "memory-leak")},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    base = parser.parse_args().base
    archive = json.loads(OUTPUT.read_bytes())["archive"] if OUTPUT.exists() else measure()
    encoded = (json.dumps(report(base, archive), sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("aligned replay drift")
        print("Verified aligned memory observations")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
