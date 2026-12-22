"""Offline scripted comparison of gateway signals and catalog coverage."""

import json
from typing import Any

import httpx
from evaluation.live_gateway import SERVICES
from evaluation.recall_script import respond

TOOLS = {
    "get_service_topology": "TOPOLOGY",
    "query_logs": "LOG",
    "query_traces": "TRACE",
    "query_metrics": "METRIC",
    "query_deployments": "DEPLOYMENT",
}


def probe(context: dict[str, Any], signal: str) -> dict[str, Any]:
    if (
        signal not in ("query_logs", "query_traces")
        or context["environment"] != "local"
        or context["read_only"] is not True
    ):
        raise ValueError("invalid probe")
    names: tuple[str, ...]
    prior = context["prior_tool_queries"]
    scope = context["required_causal_scope"]
    if not prior and not context["prior_queries"] and scope is None:
        service = "gateway"
        names = ("get_service_topology", signal)
    else:
        if (
            not scope
            or len(context["prior_queries"]) != 2
            or len(prior) != 2
            or {(q["tool_name"], q["arguments"]["service"]) for q in prior}
            != {("get_service_topology", "gateway"), (signal, "gateway")}
        ):
            raise ValueError("not a scoped replan")
        service = scope["service"]
        if service not in SERVICES or service == "gateway":
            raise ValueError("invalid downstream service")
        names = ("query_deployments", "query_metrics", "query_logs", "query_traces")
    return build(context, [(name, service) for name in names])


def sweep(context: dict[str, Any]) -> dict[str, Any]:
    """Cover local services before deciding whether a dependency needs deeper reads."""
    services = [s for s in SERVICES if s != "gateway"]
    initial = [("get_service_topology", "gateway"), ("query_traces", "gateway")]
    initial.extend((name, s) for s in services for name in ("query_metrics", "query_logs"))
    prior = context["prior_tool_queries"]
    scope = context["required_causal_scope"]
    if not prior and not scope:
        return build(context, initial)
    if len(prior) != len(initial) or {
        (q["tool_name"], q["arguments"]["service"]) for q in prior
    } != set(initial):
        raise ValueError("unexpected survey history")
    if scope is not None:
        target = scope["service"]
        if target not in services:
            raise ValueError("invalid downstream service")
        return build(context, [("query_deployments", target), ("query_traces", target)])
    if not context["previous_missing_evidence"]:
        raise ValueError("missing reason for additional reads")
    return build(context, [("query_traces", s) for s in services])


def build(context: dict[str, Any], queries: list[tuple[str, str]]) -> dict[str, Any]:
    prior = context["prior_tool_queries"]
    if (
        context["environment"] != "local"
        or context["read_only"] is not True
        or len(prior) != len(context["prior_queries"])
    ):
        raise ValueError("invalid read scope")
    seen = {(q["tool_name"], q["arguments"]["service"]) for q in prior}
    if len(set(queries)) != len(queries) or seen.intersection(queries):
        raise ValueError("duplicate probe")
    limits = context["budgets"]
    width = limits["parallelism"]
    if (
        type(width) is not int
        or not 1 <= width <= 4
        or not 1 <= len(queries) <= min(limits["calls"], limits["steps"], 8, 12 - len(prior))
    ):
        raise ValueError("probe exceeds budget")
    allowed = {(d["name"], d["source"], d["version"]) for d in context["catalog"]}
    steps = []
    calls = []
    for i, (name, service) in enumerate(queries):
        if name not in TOOLS or service not in SERVICES:
            raise ValueError("invalid tool or service")
        if (name, TOOLS[name], "2.0.0") not in allowed:
            raise ValueError("tool unavailable")
        key = f"probe-{len(prior)}-{i}"
        steps.append(
            dict(
                step_id=key,
                parallel_group=i // width,
                objective=f"Inspect {service} observations",
                expected_source=TOOLS[name],
            )
        )
        calls.append(
            dict(step_id=key, tool_name=name, tool_version="2.0.0", arguments={"service": service})
        )
    return dict(
        plan=dict(
            schema_version="1.0.0",
            plan_id="discovery",
            summary="Trace observed dependencies",
            steps=steps,
        ),
        tool_calls=calls,
    )


def scripted(signal: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        response = respond(request)
        if "plan" not in body["output_schema"]["properties"]:
            return response
        data = response.json()
        data["choices"][0]["message"]["content"] = json.dumps(
            sweep(body["context"]) if signal == "survey" else probe(body["context"], signal)
        )
        return httpx.Response(200, json=data)

    return httpx.MockTransport(handler)
