"""Evaluate phase evidence without scenario labels or recovery authority."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
from typing import Any

from scripts.capture_pg_phases import BASE, PROBE, SOURCE, capture, digest, fetch
from scripts.pg_phase_probe import CASES, NAME, SERVICE

OUTPUT = Path("evaluation/recall_development/postgres-phases.json")
Row = dict[str, Any]


def classify(row: Row) -> str:
    # This rule only covers the matched full-at-entry experiment.
    if (
        any(type(row.get(k)) is not int for k in ("capacity", "size", "idle"))
        or not row["capacity"] == row["size"] > 0
        or row["idle"] != 0
    ):
        return "unresolved"
    if row.get("outcome") == "ok":
        return (
            "completed"
            if row.get("acquired") is True
            and row.get("phase") is None
            and row.get("idle_after") is None
            else "unresolved"
        )
    idle = row.get("idle_after")
    if row.get("outcome") != "timeout" or type(idle) is not int or not 0 <= idle <= row["size"]:
        return "unresolved"
    phase = row.get("phase")
    if phase == "acquire" and row.get("acquired") is False and idle == 0:
        return "pool_wait_timeout"
    if phase in ("execute", "release") and row.get("acquired") is True:
        return str(phase) + "_timeout"
    return "unresolved"


def project(body: Row, key: str) -> Row:
    (batch,) = body["batches"]
    (scope,) = batch["scopeSpans"]
    (span,) = scope["spans"]
    names = [a["value"] for a in batch["resource"]["attributes"] if a["key"] == "service.name"]
    start, end = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
    if (
        names != [dict(stringValue=SERVICE)]
        or scope["scope"]["name"] != "agentops.development"
        or span["name"] != NAME
        or span.get("parentSpanId")
        or not 0 < start < end
        or len(key) != 32
        or not int(key, 16)
        or base64.b64decode(span["traceId"], validate=True).hex() != key
    ):
        raise ValueError("unbound development span")
    attrs = {a["key"]: a["value"] for a in span["attributes"]}
    if len(attrs) != len(span["attributes"]) or attrs.pop("db.probe.version", None) != {
        "stringValue": "1.0.0"
    }:
        raise ValueError("ambiguous probe version or attributes")
    row: Row = {}
    for field, source in (
        ("capacity", "db.probe.capacity"),
        ("idle_after", "db.probe.idle_after"),
        ("size", "db.client.connection.pool.size"),
        ("idle", "db.client.connection.pool.idle"),
    ):
        if source in attrs:
            value = attrs.pop(source)
            raw = value.get("intValue")
            if (
                len(value) != 1
                or not isinstance(raw, str)
                or not raw.isascii()
                or not raw.isdecimal()
            ):
                raise ValueError("invalid pool count")
            row[field] = int(raw)
    row["acquired"] = attrs.pop("db.probe.acquired", {}).get("boolValue")
    row["phase"] = attrs.pop("db.probe.interrupted", {}).get("stringValue")
    row["outcome"] = attrs.pop("db.probe.outcome", {}).get("stringValue")
    if (
        attrs
        or row["phase"] not in (None, "setup", "acquire", "execute", "release")
        or row["outcome"] not in ("ok", "timeout")
        or type(row["acquired"]) is not bool
        or span["status"] != ({"code": "STATUS_CODE_ERROR"} if row["outcome"] == "timeout" else {})
    ):
        raise ValueError("invalid probe result")
    return dict(**row, classification=classify(row), elapsed_ns=end - start)


def replay() -> Row:
    index = json.loads((BASE / "index.json").read_bytes())
    ids = index["ids"]
    if (
        tuple(ids) != CASES
        or len(set(ids.values())) != len(CASES)
        or index["probe"] != digest(PROBE)
        or index["source"] != digest(SOURCE)
    ):
        raise ValueError("probe archive drift")
    results = {}
    for case in CASES:
        raw = (BASE / (case + ".json")).read_bytes()
        results[case] = dict(
            **project(json.loads(raw), ids[case]), sha256=hashlib.sha256(raw).hexdigest()
        )
    return dict(
        schema_version="postgres-phases/1.0.0",
        source=index["source"],
        probe=index["probe"],
        results=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--capture-local", action="store_true")
    group.add_argument("--resume-export", action="store_true")
    args = parser.parse_args()
    if args.capture_local:
        capture()
    if args.resume_export:
        fetch()
    encoded = (json.dumps(replay(), sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("phase replay drift")
        print("Verified PostgreSQL phase replay")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
