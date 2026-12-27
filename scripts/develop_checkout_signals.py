"""Offline scripted validation of competing checkout signals from admitted observations."""

import json
from typing import Any

import httpx

from scripts.develop_signal_pairs import SIGNALS, paired_transport, requirement

Row = dict[str, Any]
SERVICES = ("order", "inventory", "payment")


def checked(context: Row, report: Row, start: int, end: int) -> Row:
    if context["incident_id"] != report["incident_id"]:
        raise ValueError("different incident")
    if not report["candidates"]:
        return report
    if len(report["candidates"]) != 1 or any(
        c["counter_evidence_ids"] for c in report["candidates"]
    ):
        raise ValueError("unsupported scripted report")
    candidate = report["candidates"][0]
    if (
        candidate["candidate_id"] not in SIGNALS
        or candidate["missing_evidence"]
        or report["missing_evidence"]
    ):
        raise ValueError("requires an unopposed signal pair")

    def handoff(reason: str) -> Row:
        return dict(
            report,
            disposition="HUMAN_HANDOFF",
            candidates=[],
            missing_evidence=[reason],
            explanation="Checkout path and downstream evidence require review.",
        )

    rows = {}
    seen = set()
    for item in context["observations"]:
        source = item["source"]
        if source not in ("metrics", "logs", "traces"):
            continue
        ref = item["id"]
        if ref in seen or ref not in context["evidence_ids"]:
            return handoff("Distinct admitted observations required")
        seen.add(ref)
        try:
            values = json.loads(item["summary"])
        except (TypeError, ValueError):
            return handoff("Readable observation required")
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            return handoff("One observation per source required")
        record = values[0]
        service = record.get("service")
        if service not in (*SERVICES, "gateway") or (service, source) in rows:
            return handoff("Unambiguous service observations required")
        rows[service, source] = (ref, record)
    required = {(s, k) for s in SERVICES for k in ("logs", "metrics")} | {("gateway", "traces")}
    if set(rows) != required or context["unavailable_reads"]:
        return handoff("Complete checkout survey required")
    matches = []
    for service in SERVICES:
        mid, metric = rows[service, "metrics"]
        lid, log = rows[service, "logs"]
        for cause, signal in SIGNALS.items():
            if log.get("event") != signal.event:
                continue
            pair = dict(
                candidate_id=cause, supporting_evidence_ids=[mid, lid], counter_evidence_ids=[]
            )
            if requirement(context, pair, start, end):
                return handoff("Unverified competing signal")
            matches.append((cause, service, metric["unix_second"], {mid, lid}))
    if len(matches) != 1:
        return handoff("Unique downstream explanation required")
    cause, service, second, support = matches[0]
    if cause != candidate["candidate_id"] or support != set(candidate["supporting_evidence_ids"]):
        return handoff("Citations must match the observed service")
    tid, trace = rows["gateway", "traces"]
    path = trace.get("http_path")
    expected = {"gateway": 502, "order": 502}
    expected[service] = SIGNALS[cause].status
    if (
        not isinstance(path, dict)
        or path != expected
        or any(type(v) is not int for v in path.values())
        or type(trace.get("unix_second")) is not int
        or trace["unix_second"] != second
    ):
        return handoff("Matching checkout path and observation time required")
    return dict(
        report,
        candidates=[
            dict(candidate, supporting_evidence_ids=[*candidate["supporting_evidence_ids"], tid])
        ],
    )


def transport(start: int, end: int) -> httpx.MockTransport:
    baseline = paired_transport(start, end)

    def handler(request: httpx.Request) -> httpx.Response:
        response = baseline.handle_request(request)
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "plan" in body["output_schema"]["properties"]:
            return response
        data = response.json()
        message = data["choices"][0]["message"]
        message["content"] = json.dumps(
            checked(body["context"], json.loads(message["content"]), start, end)
        )
        return httpx.Response(200, json=data)

    return httpx.MockTransport(handler)
