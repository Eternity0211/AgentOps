"""Bounded development trace projection before the local summary size limit."""

import json
import re
from collections.abc import Mapping
from typing import Any

import httpx

from agentops_incident_commander.application import ToolAdapterContext
from evaluation.live_gateway import SERVICES, VERSION, LocalReadAdapter

POLICY = "memory-attributes/1.0.0"
TEMPO = "http://127.0.0.1:13200/api/"


def project(detail: dict[str, Any], service: str) -> tuple[list[dict[str, Any]], int]:
    rows = []
    scanned = 0
    for batch in detail["batches"]:
        names = [
            a["value"]["stringValue"]
            for a in batch["resource"]["attributes"]
            if a["key"] == "service.name"
        ]
        if len(names) != 1:
            raise ValueError("ambiguous span service")
        for scope in batch["scopeSpans"]:
            for span in scope.get("spans", []):
                scanned += 1
                if names[0] != "agentops-simulator-" + service:
                    continue
                attributes = [
                    a for a in span.get("attributes", []) if a["key"].startswith("process.memory.")
                ]
                if attributes:
                    rows.append(
                        {
                            "service": names[0],
                            "end": span["endTimeUnixNano"],
                            "attributes": attributes,
                        }
                    )
    return rows, scanned


class MemoryTraceAdapter(LocalReadAdapter):
    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if (
            self.tool != "query_traces"
            or set(arguments) != {"service"}
            or arguments["service"] not in SERVICES
        ):
            raise ValueError("invalid memory query")
        service = str(arguments["service"])
        params = {
            "tags": f'service.name="agentops-simulator-{service}"',
            "start": str(int(self.start.timestamp())),
            "end": str(int(self.end.timestamp())),
            "limit": "8",
        }
        requests: list[dict[str, Any]] = [{"endpoint": TEMPO + "search", "parameters": params}]
        scanned = 0
        records = []
        async with httpx.AsyncClient(
            timeout=10, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            search = await self._get(client, TEMPO + "search", params)
            hits = search.get("traces", [])
            if len(hits) > 8:
                raise ValueError("trace search overflow")
            identifiers = set()
            for hit in hits:
                key = hit["traceID"]
                if not re.fullmatch("[0-9a-fA-F]{1,32}", key) or not int(key, 16):
                    raise ValueError("invalid trace identity")
                identifier = key.lower().zfill(32)
                if identifier in identifiers:
                    raise ValueError("replayed trace")
                identifiers.add(identifier)
                endpoint = TEMPO + "traces/" + identifier
                requests.append({"endpoint": endpoint, "parameters": {}})
                detail = await self._get(client, endpoint, {})
                rows, total = project(detail, service)
                records.extend(rows)
                scanned += total
        summary = json.dumps(records, sort_keys=True, separators=(",", ":"))
        if len(summary) > 12000:
            raise ValueError("memory projection exceeds summary budget")
        provenance = {
            "tool": self.tool,
            "version": VERSION.value,
            "service": service,
            "window_start": self.start.isoformat(),
            "window_end": self.end.isoformat(),
            "requests": requests,
            "summary_policy": POLICY,
            "spans_scanned": scanned,
            "out_of_scope": scanned - len(records),
            "dropped_records": 0,
        }
        return {
            "source": "traces",
            "summary": summary,
            "complete_window": False,
            "records_seen": len(records),
            "provenance": json.dumps(provenance, sort_keys=True),
        }
