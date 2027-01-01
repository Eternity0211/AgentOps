"""Bounded projection of PostgreSQL save and timeout events in the local order service."""

import json
import re
from collections.abc import Mapping
from typing import Any

import httpx
from evaluation.live_gateway import LocalReadAdapter
from evaluation.recall_telemetry import nanos

from agentops_incident_commander.application import ToolAdapterContext
from scripts.develop_dependency_intervals import identity, provenance
from scripts.develop_http_intervals import Window

Row = dict[str, Any]
POLICY = "postgres-events/1.0.0"
TIMEOUT = "dependency_pool_acquire_timeout"


def project(window: Window, body: Row) -> list[Row]:
    data = body["data"]
    if (
        window.service != "order"
        or body["status"] != "success"
        or body.get("warnings")
        or data["resultType"] != "streams"
        or not isinstance(data["result"], list)
    ):
        raise ValueError("invalid postgres query")
    rows: list[Row] = []
    for stream in data["result"]:
        labels = stream["stream"]
        if labels["service_name"] != "agentops-simulator-order":
            raise ValueError("foreign postgres log")
        for entry in stream["values"]:
            if (
                len(entry) not in (2, 3)
                or not re.fullmatch("[0-9]{1,19}", entry[0])
                or not nanos(window.start) <= int(entry[0]) < nanos(window.end)
            ):
                raise ValueError("invalid postgres event")
            metadata = entry[2] if len(entry) == 3 else {}
            if set(labels) & set(metadata):
                raise ValueError("ambiguous event")
            fields = {**labels, **metadata}
            if fields["dependency"] != "postgres" or len(rows) >= 39:
                raise ValueError("foreign or saturated query")
            row: Row = dict(
                event_ns=int(entry[0]),
                trace_id=identity(fields["trace_id"], 32),
                span_id=identity(fields["span_id"], 16),
            )
            if entry[1] == TIMEOUT:
                for name in ("pool_size", "pool_idle"):
                    if not re.fullmatch("[0-9]{1,5}", fields[name]):
                        raise ValueError("invalid pool state")
                    row[name] = int(fields[name])
                row["kind"] = "timeout"
            elif (
                entry[1] == "dependency_operation"
                and fields["operation"] in ("ready", "save_order")
                and fields["result"] in ("ok", "error")
            ):
                row.update(kind=fields["operation"], result=fields["result"])
            else:
                raise ValueError("unrecognized postgres event")
            rows.append(row)
    return rows


class PostgresLogs(LocalReadAdapter):
    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if self.tool != "query_logs" or arguments != {"service": "order"}:
            raise ValueError("invalid database scope")
        window = Window("order", self.start, self.end)
        endpoint, params = window.request("logs")
        params["query"] += ' |~ "^dependency_(operation|pool_acquire_timeout)$"'
        async with httpx.AsyncClient(
            timeout=10, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            rows = project(window, await self._get(client, endpoint, params))
        summary = json.dumps(rows, sort_keys=True)
        spec = json.loads(provenance(window, "logs", summary))
        spec.update(summary_policy=POLICY, requests=[dict(endpoint=endpoint, parameters=params)])
        return dict(
            source="logs",
            summary=summary,
            records_seen=len(rows),
            complete_window=False,
            provenance=json.dumps(spec, sort_keys=True),
        )
