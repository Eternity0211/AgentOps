"""Scripted development probe using only the graph's validated causal scope."""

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
    limits = context["budgets"]
    if len(names) > min(limits["calls"], limits["steps"], limits["parallelism"], 4):
        raise ValueError("probe exceeds budget")
    allowed = {(d["name"], d["source"], d["version"]) for d in context["catalog"]}
    steps = []
    calls = []
    for i, name in enumerate(names):
        if (name, TOOLS[name], "2.0.0") not in allowed:
            raise ValueError("tool unavailable")
        key = f"probe-{len(prior)}-{i}"
        steps.append(
            dict(
                step_id=key,
                parallel_group=0,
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
        data["choices"][0]["message"]["content"] = json.dumps(probe(body["context"], signal))
        return httpx.Response(200, json=data)

    return httpx.MockTransport(handler)
