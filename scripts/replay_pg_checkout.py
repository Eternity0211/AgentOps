"""Offline checkout phase attribution. Case labels are used only for archive lookup."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.capture_pg_checkout import ROOT, TRIAL
from scripts.capture_pg_phases import PROBE, SOURCE, digest
from scripts.common_checkout import DatabaseTrace, attributes
from scripts.pg_phase_probe import CASES
from scripts.replay_pg_phases import classify

OUTPUT = Path("evaluation/recall_development/postgres-checkout-phases.json")
Row = dict[str, Any]


def project(detail: Row, key: str, status: int) -> Row:
    body = deepcopy(detail)
    owners: dict[str, Row] = {}
    spans: list[Row] = []
    for batch in body["batches"]:
        (service,) = [
            a["value"] for a in batch["resource"]["attributes"] if a["key"] == "service.name"
        ]
        owner = service["stringValue"]
        if owners.setdefault(owner, deepcopy(batch["resource"])) != batch["resource"]:
            raise ValueError("conflicting checkout resources")
        # Map the two isolated service names to their roles for the existing edge verifier.
        service["stringValue"] = service["stringValue"].replace("-phase-", "-")
        spans.extend(s for scope in batch["scopeSpans"] for s in scope["spans"])
    if sorted(owners) != sorted(
        "agentops-simulator-" + n for n in ("phase-gateway", "phase-order", "inventory", "payment")
    ):
        raise ValueError("unexpected checkout owners")
    (gateway,) = [s for s in spans if s["name"] == "POST /v1/checkout"]
    start = datetime.fromtimestamp(int(gateway["startTimeUnixNano"]) // 10**9, tz=UTC)
    row = DatabaseTrace("query_traces", start, start + timedelta(seconds=10)).observation(body, key)
    save = row["save"]
    (span,) = [s for s in spans if s["name"] == "postgres.save_order"]
    fields = attributes(span)
    if (
        fields["db.probe.version"] != {"stringValue": "1.0.0"}
        or row["memory"]
        or row["redis_status"]
        or row["redis_error"] is not None
        or row["transport"]
    ):
        raise ValueError("competing evidence or version drift")
    if row["http"] != dict(
        gateway=status, order=503 if save["error"] else 200, inventory=200, payment=200
    ) or status != (502 if save["error"] else 200):
        raise ValueError("inconsistent HTTP outcome")
    result: Row = dict(
        size=save["size"],
        idle=save["idle"],
        capacity=int(fields["db.probe.capacity"]["intValue"]),
        acquired=fields["db.probe.acquired"]["boolValue"],
        inserted=fields["db.probe.insert"]["boolValue"],
        outcome=fields.get("db.probe.outcome", {}).get("stringValue"),
        phase=fields.get("db.probe.interrupted", {}).get("stringValue"),
    )
    if "db.probe.idle_after" in fields:
        result["idle_after"] = int(fields["db.probe.idle_after"]["intValue"])
    classification = classify(result)
    if result["acquired"] is not result["inserted"] or save["error"] != (
        result["outcome"] == "timeout"
    ):
        classification = "unresolved"
    return dict(
        **result,
        classification=classification,
        http=row["http"],
        elapsed_ns=save["end"] - save["start"],
    )


def replay() -> Row:
    seen = set()
    runs = {}
    for root in (ROOT.parent / "v1", ROOT):
        index = json.loads((root / "index.json").read_bytes())
        trial = TRIAL if root == ROOT else root / "trial.py"
        if index["hashes"] != {
            PROBE.name: digest(PROBE),
            SOURCE.name: digest(SOURCE),
            TRIAL.name: digest(trial),
        }:
            raise ValueError("probe source drift")
        if root == ROOT and index["absent"] != dict.fromkeys(CASES, True):
            raise ValueError("rollback unverified")
        results = {}
        for name in CASES:
            key = index["ids"][name]
            if key in seen:
                raise ValueError("reused checkout")
            seen.add(key)
            raw = (root / (name + ".json")).read_bytes()
            results[name] = dict(
                **project(json.loads(raw), key, index["status"][name]),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        runs[root.name] = dict(hashes=index["hashes"], results=results, absent=index.get("absent"))
    return dict(schema_version="postgres-checkout-phases/1.0.0", runs=runs)


if __name__ == "__main__":
    encoded = (json.dumps(replay(), sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("checkout phase replay drift")
        print("Verified checkout phase replay")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
