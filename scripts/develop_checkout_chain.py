"""Read-only development check of checkout propagation. No root-cause or recovery authority."""

import asyncio
import base64
import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from evaluation.collect_recall_memory import acquire
from evaluation.live_evidence import ExperimentEvidence
from evaluation.live_gateway import VERSION, LocalReadAdapter
from evaluation.recall_telemetry import nanos

from agentops_incident_commander.application import ToolAdapterContext
from agentops_incident_commander.domain import (
    ActorId,
    CorrelationId,
    IncidentId,
    Principal,
    Role,
    TenantId,
    WorkflowRunId,
    validate_evidence_content,
)
from scripts.develop_http_intervals import IntervalAdapter, Window

Row = dict[str, Any]
TEMPO = "http://127.0.0.1:13200/api/"
POLICY = "checkout-propagation/1.0.0"
ROUTES = {
    "gateway": "/v1/checkout",
    "order": "/v1/orders",
    "inventory": "/v1/reservations",
    "payment": "/v1/authorizations",
}


def identifier(raw: str, size: int) -> bytes:
    value = base64.b64decode(raw, validate=True)
    if len(value) != size or not any(value):
        raise ValueError("invalid span identity")
    return value


def chain(
    detail: Row,
    trace_id: str,
    start: int,
    end: int,
    *,
    allow_transport: bool = False,
    allow_late_payment: bool = False,
) -> dict[str, int]:
    """Require a single unambiguous synchronous HTTP path per checkout."""
    spans = {}
    seen = set()
    for batch in detail["batches"]:
        names = [
            a["value"]["stringValue"]
            for a in batch["resource"]["attributes"]
            if a["key"] == "service.name"
        ]
        if len(names) != 1 or not names[0].startswith("agentops-simulator-"):
            raise ValueError("ambiguous resource")
        service = names[0].removeprefix("agentops-simulator-")
        for scope in batch["scopeSpans"]:
            for span in scope["spans"]:
                sid = identifier(span["spanId"], 8)
                if sid in seen or identifier(span["traceId"], 16).hex() != trace_id:
                    raise ValueError("duplicate or foreign span")
                seen.add(sid)
                if not span["name"].startswith("POST "):
                    continue
                fields = {}
                for a in span["attributes"]:
                    if a["key"] in fields:
                        raise ValueError("duplicate span attribute")
                    fields[a["key"]] = a["value"]
                client = span["kind"] == "SPAN_KIND_CLIENT"
                target = fields["server.address"]["stringValue"] if client else service
                transport = (
                    allow_transport
                    and client
                    and (
                        target in ("order", "inventory")
                        or (allow_late_payment and target == "payment")
                    )
                    and "http.response.status_code" not in fields
                    and fields.get("error.type") == {"stringValue": "transport"}
                    and span.get("status", {}).get("code") == "STATUS_CODE_ERROR"
                )
                code = (
                    None
                    if transport
                    else fields.get("http.response.status_code", {}).get("intValue", "")
                )
                left, right = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
                if (
                    target not in ROUTES
                    or (client and target == service)
                    or fields["http.route"]["stringValue"] != ROUTES[target]
                    or span["name"] != "POST " + (target if client else ROUTES[target])
                    or span["kind"] not in ("SPAN_KIND_CLIENT", "SPAN_KIND_SERVER")
                    or (
                        not transport
                        and (not isinstance(code, str) or not re.fullmatch("[1-5][0-9]{2}", code))
                    )
                    or not start <= left <= right <= end
                ):
                    raise ValueError("invalid checkout span")
                key = (service, target)
                if key in spans:
                    raise ValueError("ambiguous checkout path")
                parent = identifier(span["parentSpanId"], 8) if span.get("parentSpanId") else None
                spans[key] = (sid, parent, left, right, None if code is None else int(code))
    root = spans.pop(("gateway", "gateway"), None)
    if root is None:
        raise ValueError("missing checkout server")
    if root[1] is not None:
        raise ValueError("unexpected checkout parent")
    servers = {"gateway": root}
    for source, target in (("gateway", "order"), ("order", "inventory"), ("order", "payment")):
        if target != "order" and (source, target) not in spans and (target, target) not in spans:
            continue
        client = spans.pop((source, target), None)
        child = spans.pop((target, target), None)
        if not client or not child or child[4] is None:
            raise ValueError("missing checkout edge")
        if client[4] is None:
            late = (
                allow_late_payment
                and target == "payment"
                and child[4] == 200
                and child[3] > client[3]
            )
            if servers[source][4] != 502 or (not late if target == "payment" else child[4] < 500):
                raise ValueError("inconsistent transport failure")
        elif client[4] != child[4]:
            raise ValueError("missing or contradictory dependency")
        for a, b in ((servers[source], client), (client, child)):
            # A client can abandon the request before the server finishes.
            if b[1] != a[0] or not a[2] <= b[2] <= a[3] or (a[4] is not None and b[3] > a[3]):
                raise ValueError("disconnected checkout spans")
        servers[target] = child
    if spans:
        raise ValueError("unrecognized checkout edge")
    return {service: span[4] for service, span in servers.items() if span[4] is not None}


class CheckoutAdapter(LocalReadAdapter):
    policy = POLICY

    def observation(self, detail: Row, key: str) -> Row:
        return dict(chain(detail, key, nanos(self.start), nanos(self.end)))

    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if self.tool != "query_traces" or arguments != {"service": "gateway"}:
            raise ValueError("invalid trace scope")
        params = dict(
            tags='service.name="agentops-simulator-gateway" name="POST /v1/checkout"',
            start=str(nanos(self.start) // 10**9),
            end=str(nanos(self.end) // 10**9),
            limit="8",
        )
        requests = [dict(endpoint=TEMPO + "search", parameters=params)]
        rows = []
        seen = set()
        async with httpx.AsyncClient(
            timeout=5, transport=self.transport, trust_env=False, follow_redirects=False
        ) as client:
            hits = (await self._get(client, TEMPO + "search", params))["traces"]
            if not 0 < len(hits) < 8:
                raise ValueError("absent or saturated trace search")
            for hit in hits:
                raw = hit["traceID"]
                if not re.fullmatch("[0-9a-fA-F]{1,32}", raw):
                    raise ValueError("invalid trace identity")
                key = raw.lower().zfill(32)
                if key in seen:
                    raise ValueError("replayed trace")
                seen.add(key)
                endpoint = TEMPO + "traces/" + key
                requests.append(dict(endpoint=endpoint, parameters={}))
                detail = await self._get(client, endpoint, {})
                rows.append(self.observation(detail, key))
        provenance = dict(
            tool=self.tool,
            version=VERSION.value,
            service="gateway",
            summary_policy=self.policy,
            window_start=self.start.isoformat(),
            window_end=self.end.isoformat(),
            requests=requests,
            dropped_records=0,
        )
        return dict(
            source="traces",
            summary=json.dumps(rows, sort_keys=True),
            records_seen=len(rows),
            complete_window=False,
            provenance=json.dumps(provenance, sort_keys=True),
        )


async def collect(
    root: Path, start: datetime, end: datetime, transport: httpx.AsyncBaseTransport | None = None
) -> Row:
    if end > datetime.now(UTC):
        raise ValueError("future interval")
    if any(root.iterdir()):
        raise ValueError("fresh evidence directory required")
    run = uuid4().hex
    principal = Principal(ActorId("dev"), TenantId("local-evaluation"), frozenset({Role.OPERATOR}))
    incident = IncidentId("interval-" + run)
    journal: list[Row] = []
    scope = (root, incident, principal)
    ids = (WorkflowRunId("wf-" + run), CorrelationId("corr-" + run), journal.append)
    store = await acquire(
        *scope,
        "gateway",
        *ids,
        "query_traces",
        CheckoutAdapter("query_traces", start, end, transport=transport),
    )
    store = await acquire(
        *scope,
        "order",
        *ids,
        "query_metrics",
        IntervalAdapter("query_metrics", start, end, transport=transport),
        store,
    )
    result = verified_result(store, principal, start, end, datetime.now(UTC))
    with (root / "audit.json").open("x", encoding="utf-8") as f:
        json.dump(
            dict(result=result, events=journal, evidence_ids=[i.value for i in store.records]),
            f,
            sort_keys=True,
        )
    return result


def verified_result(
    store: ExperimentEvidence, principal: Principal, start: datetime, end: datetime, now: datetime
) -> Row:
    incident = store.incident
    if len(store.records) != 2 or {e.tool_name for e in store.records.values()} != {
        "query_traces",
        "query_metrics",
    }:
        raise ValueError("expected one trace and one metric record")
    outputs = {}
    for item in store.records.values():
        content = store.storage.retrieve(
            item.artifact_id, incident_id=incident, principal=principal, at=now
        )
        validate_evidence_content(item, content, at=now)
        payload = json.loads(content.content)
        spec = json.loads(payload["provenance"])
        if (
            spec["call_id"] != item.lineage.tool_call_id.value
            or item.incident_id != incident
            or item.tenant_id != principal.tenant_id
            or item.is_expired(at=now)
            or item.observed_from != start
            or item.observed_to != end
            or spec["window_start"] != start.isoformat()
            or spec["window_end"] != end.isoformat()
        ):
            raise ValueError("unbound interval")
        rows = json.loads(payload["summary"])
        if (
            not isinstance(rows, list)
            or len(rows) != spec["records_seen"]
            or spec["dropped_records"] != 0
        ):
            raise ValueError("incomplete projection")
        if item.tool_name == "query_metrics":
            expected = Window("order", start, end).provenance(
                "metrics", payload["summary"], spec["scanned"]
            )
            if any(spec[k] != v for k, v in expected.items()):
                raise ValueError("metric provenance mismatch")
        elif (
            item.tool_name != "query_traces"
            or spec["service"] != "gateway"
            or not rows
            or spec["summary_policy"] != POLICY
            or len(spec["requests"]) != 1 + len(rows)
        ):
            raise ValueError("trace provenance mismatch")
        outputs[item.tool_name] = rows
    traces = outputs["query_traces"]
    metric = any(
        r["route"] == ROUTES["order"] and r["status"] == "500" for r in outputs["query_metrics"]
    )
    return dict(
        policy=POLICY,
        start=start.isoformat(),
        end=end.isoformat(),
        traces=traces,
        order_500_metric=metric,
        corroborated_order_500=metric and all(t == {"gateway": 502, "order": 500} for t in traces),
    )


WINDOWS = (
    ("fault", "05:59:29", 52),
    ("inventory", "05:55:40", 60),
    ("baseline", "05:58:28", 70),
    ("after", "06:00:39", 70),
)


async def historical(base: Path) -> Row:
    base.mkdir(parents=True)
    results = {}
    for name, stamp, duration in WINDOWS:
        end = datetime.fromisoformat("2026-12-23T" + stamp + "+00:00")
        root = base / name
        root.mkdir()
        row = await collect(root, end - timedelta(seconds=duration), end)
        row["sha256"] = {
            file: hashlib.sha256((root / file).read_bytes()).hexdigest()
            for file in ("audit.json", "evidence-records.json", "evidence-records-1.json")
        }
        results[name] = row
    return dict(schema_version="checkout-chain-development/1.0.0", windows=results)


if __name__ == "__main__":
    base = Path(__file__).resolve().parents[1] / "artifacts" / "checkout-chain" / uuid4().hex
    summary = asyncio.run(historical(base))
    with (base / "summary.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(summary, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(base / "summary.json")
