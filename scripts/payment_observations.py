"""Replay payment observations without inferring configuration or recovery."""

import argparse
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.recall_telemetry import nanos
from evaluation.resident_adapter import Resident

from scripts.common_checkout import PaymentTraceAdapter
from scripts.common_checkout_gate import result
from scripts.verify_common_checkout import PUBLIC, SEVEN, order_consistent, restore, verified_rows

PLAN = (*SEVEN[:-1], ("gateway", "traces", PaymentTraceAdapter.policy))
OUTPUT = PUBLIC.with_name("payment-observations.json")
Row = dict[str, Any]


def observation(t: Row, left: int, right: int) -> str:
    if not (
        left
        <= t["order_start"]
        <= t["redis_start"]
        <= t["redis_end"]
        <= t["inventory_end"]
        <= t["payment_start"]
        <= t["client_end"]
        <= t["order_end"]
        <= right
        and t["payment_start"] <= t["payment_end"] <= right
        and not t["memory"]
        and not t["redis_status"]
        and t["redis_error"] is None
    ):
        return "unresolved"
    if (
        t["transport"] is True
        and t["payment_end"] > t["client_end"]
        and t["http"] == dict(gateway=502, order=502, inventory=200, payment=200)
    ):
        return "payment_completed_after_client_error"
    if t["transport"] is False and t["payment_end"] <= t["client_end"]:
        if t["http"] == dict(gateway=502, order=502, inventory=200, payment=503):
            return "payment_http_503"
        if t["http"] == dict(gateway=200, order=200, inventory=200, payment=200):
            return "all_http_200"
    return "unresolved"


def inventory_clear(metrics: list[Row], logs: list[Row]) -> bool:
    return not any(e["result"] == "error" and e["increase"] != 0 for e in metrics) and not any(
        e["result"] == "error" for e in logs
    )


def checkout_observations(
    store: ExperimentEvidence, data: list[list[Row]]
) -> tuple[str, list[Row]]:
    first, last, metric, log, om, ol, *extra, trace = store.records.values()
    if extra:
        pm, pl = extra
        if (pm.observed_from, pm.observed_to, pl.observed_from, pl.observed_to) != (
            om.observed_from,
            om.observed_to,
            ol.observed_from,
            ol.observed_to,
        ):
            raise ValueError("unbound payment reads")
    if not (
        first.observed_to
        <= trace.observed_from
        == metric.observed_from
        == log.observed_from
        == om.observed_from
        == ol.observed_from
        and trace.observed_to == log.observed_to == ol.observed_to <= last.observed_from
        and metric.observed_to == om.observed_to == trace.observed_to + timedelta(seconds=20)
        and last.observed_to - first.observed_from <= timedelta(seconds=30)
        and Resident.model_validate(data[0][0]).identity
        == Resident.model_validate(data[1][0]).identity
    ):
        raise ValueError("unbound payment interval")
    left, right = nanos(trace.observed_from), nanos(trace.observed_to)
    rows = sorted(data[-1], key=lambda t: t["order_start"])
    if not order_consistent(
        data[4], data[5], rows, left, right, nanos(om.observed_to), payment=True
    ):
        raise ValueError("unmatched order observations")
    observations = {observation(t, left, right) for t in rows}
    label = (
        next(iter(observations))
        if len(observations) == 1 and inventory_clear(data[2], data[3])
        else "unresolved"
    )
    return label, rows


def review(store: ExperimentEvidence) -> Row:
    data = verified_rows(store, PLAN)
    label, rows = checkout_observations(store, data)
    return dict(
        observation=label,
        decision=result(store, "missing_independent_payment_evidence"),
        order_error_logs=len(data[5]),
        gateway=[t["http"]["gateway"] for t in rows],
        payment=[t["http"]["payment"] for t in rows],
        server_duration_ns=[t["payment_end"] - t["payment_start"] for t in rows],
        server_minus_client_end_ns=[t["payment_end"] - t["client_end"] for t in rows],
    )


def replay(root: Path) -> Row:
    windows = {}
    seen = set()
    for name in ("baseline", "bad-configuration", "downstream-latency"):
        path = root / name
        store = restore(path, count=7)
        if store.incident in seen:
            raise ValueError("reused capture")
        seen.add(store.incident)
        windows[name] = dict(
            **review(store),
            hashes={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [path / "audit.jsonl", *path.glob("evidence-records*.json")]
            },
        )
    return dict(schema_version="payment-observations/1.0.0", windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    encoded = (
        json.dumps(replay(parser.parse_args().root), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("payment replay drift")
        print("Verified payment observations")
    else:
        with OUTPUT.open("xb") as f:
            f.write(encoded)
