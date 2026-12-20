"""FC4h parsers for verified local Tool Gateway v2 evidence."""

import base64
import json
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from agentops_incident_commander.domain import Evidence
from evaluation.memory_evidence import GcPhase, MemorySample
from evaluation.memory_trace_adapter import POLICY


def nanos(value: datetime) -> int:
    return (value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 1000


def _records(item: Evidence, content: bytes, service: str, source: str) -> list[dict[str, Any]]:
    payload = json.loads(content)
    provenance = payload["provenance"]
    query = item.normalized_query.as_dict()
    encoded = "".join(
        value for key, value in sorted(query.items()) if re.fullmatch(r"request_spec_[0-9]{2}", key)
    )
    spec = json.loads(provenance)
    rows = json.loads(payload["summary"])
    if not (
        query["source"] == source
        and query["request_spec_encoding"] == "base64url-json-v1"
        and base64.urlsafe_b64encode(provenance.encode()).decode() == encoded
        and spec["service"] == service
        and spec["tool"] == item.tool_name == "query_" + source
        and spec["version"] == item.tool_version == "2.0.0"
        and spec["call_id"] == item.lineage.tool_call_id.value
        and spec["window_start"] == item.observed_from.isoformat()
        and spec["window_end"] == item.observed_to.isoformat()
        and spec["dropped_records"] == 0
        and isinstance(rows, list)
        and len(rows) == spec["records_seen"]
        and all(isinstance(row, dict) for row in rows)
    ):
        raise ValueError("invalid gateway provenance")
    if source == "traces" and not (
        spec["summary_policy"] == POLICY
        and spec["out_of_scope"] >= 0
        and spec["spans_scanned"] == len(rows) + spec["out_of_scope"]
    ):
        raise ValueError("invalid projection accounting")
    return rows


def _integer(value: object) -> int:
    if type(value) not in (int, str) or not re.fullmatch("[0-9]{1,20}", str(value)):
        raise ValueError("invalid telemetry integer")
    return int(str(value))


def trace_samples(item: Evidence, content: bytes, service: str) -> tuple[MemorySample, ...]:
    samples = []
    for span in _records(item, content, service, "traces"):
        if span["service"] != "agentops-simulator-" + service:
            continue
        fields: dict[str, Any] = {}
        for attr in span["attributes"]:
            key = attr["key"]
            if not isinstance(key, str) or not key.startswith("process.memory."):
                continue
            name = key.removeprefix("process.memory.")
            value = attr["value"]
            if name in fields or not isinstance(value, dict) or len(value) != 1:
                raise ValueError("ambiguous memory attribute")
            fields[name] = value["stringValue" if name == "gc.phase" else "intValue"]
        if not fields:
            continue
        end = _integer(span["end"])
        if not nanos(item.observed_from) <= end <= nanos(item.observed_to):
            raise ValueError("sample outside query")
        samples.append(
            MemorySample(
                end,
                _integer(fields["retained_bytes"]),
                _integer(fields["retention_allocations"]),
                _integer(fields["retention_releases"]),
                _integer(fields["retention_limit_bytes"]),
                (item.id.value,),
                _integer(fields["gc.cycle"]) if "gc.cycle" in fields else None,
                GcPhase(fields["gc.phase"]) if "gc.phase" in fields else None,
            )
        )
    if not 5 <= len(samples) <= 256 or len({s.retention_limit_bytes for s in samples}) != 1:
        raise ValueError("incomplete or inconsistent memory series")
    return tuple(sorted(samples, key=lambda s: s.observed_at_unix_nano))


def request_errors(item: Evidence, content: bytes, service: str) -> bool:
    rows = _records(item, content, service, "metrics")
    window = (item.observed_to - item.observed_from) // timedelta(milliseconds=1)
    expected = (
        "sum by (route,status,service_version) (increase(simulator_http_server_requests_total"
        + '{service_name="agentops-simulator-'
        + service
        + '"}['
        + str(window)
        + "ms]))"
    )
    if len(rows) != 3 or rows[0]["query"] != expected or window < 1:
        return False
    for row in rows[0]["series"]:
        timestamp, count = row["value"]
        status = row["metric"]["status"]
        if (
            isinstance(count, str)
            and timestamp == item.observed_to.timestamp()
            and re.fullmatch("5[0-9]{2}", status)
            and math.isfinite(float(count))
            and float(count) >= 1
        ):
            return True
    return False
