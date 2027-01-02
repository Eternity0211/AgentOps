"""Exercise the structured diagnosis adapter using only in-process HTTP mocks."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

import httpx
from evaluation.live_evidence import ExperimentEvidence
from evaluation.structured_model import (
    ModelPurpose,
    StructuredEvaluationModel,
    StructuredTransportProfile,
    fingerprint,
)

from scripts import checkout_reports as reports
from scripts.checkout_context import ALIASES, Row, build, size
from scripts.verify_common_checkout import restore

OUTPUT = reports.OUTPUT.with_name("checkout-context.json")
PROFILE = StructuredTransportProfile.CANDIDATE_1_12


def answer(context: Row, mode: str) -> Row:
    """Scripted transport fixture. Only the serialized context is available."""
    traces = context["reads"][-1]["rows"]
    response: Row = dict(schema_version="1.0.0", incident_id=context["incident_id"])
    if all(t["http"]["order"] == 500 for t in traces):
        key, offset = "order-status-500", 4
    elif all(t.get("redis_error") == "timeout" for t in traces):
        key, offset = "reservation-timeout", 2
    elif all(t["http"].get("payment") == 503 for t in traces):
        key, offset = "payment-http-503", 6
    elif all(t.get("transport") and t["payment_end"] > t["client_end"] for t in traces):
        key, offset = "late-payment", 6
    elif all(t.get("memory") for t in traces):
        key, offset = "order-retention", 0
    elif all(t.get("save", {}).get("error") for t in traces):
        key, offset = "save-error", 8
    else:
        return dict(
            response,
            disposition="HUMAN_HANDOFF",
            missing_evidence=["No observed failure."],
            explanation="Review required.",
        )
    ids = [context["reads"][i]["id"] for i in (offset, offset + 1, 10)]
    if mode == "unknown":
        ids[-1] = "unavailable-id"
    candidate = dict(
        context["vocabulary"][key],
        candidate_id=key,
        rank=1,
        supporting_evidence_ids=ids,
        counter_evidence_treatment="NOT_APPLICABLE",
        confidence_basis_points=0,
        missing_evidence=["Additional evidence needed."] if mode == "gap" else [],
    )
    return dict(
        response,
        disposition="CANDIDATES",
        candidates=[candidate],
        explanation=context["explanation"],
    )


async def exercise(store: ExperimentEvidence, mode: str, forbidden: set[str]) -> Row:
    context = build(store)
    requests: list[str] = []
    journal: list[Row] = []

    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        user = json.loads(payload["messages"][1]["content"])
        if (
            any(label in request.content.decode().lower() for label in forbidden)
            or user["context"] != context
        ):
            raise ValueError("label exposure or wire context drift")
        if bool(requests) != ("repair" in user) or "unavailable-id" in request.content.decode():
            raise ValueError("invalid repair")
        requests.append(fingerprint(payload))
        output = answer(user["context"], mode)
        return httpx.Response(
            200,
            json=dict(
                usage=dict(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                choices=[dict(finish_reason="stop", message=dict(content=json.dumps(output)))],
            ),
        )

    adapter = StructuredEvaluationModel(
        "mock-only",
        journal.append,
        max_calls=2,
        transport=httpx.MockTransport(handle),
        profile=PROFILE,
    )
    response = adapter.invoke(ModelPurpose.DIAGNOSE, context)
    if (
        requests != [e["request_hash"] for e in journal if e["status"] == "STARTED"]
        or requests[-1] != response.request_hash
    ):
        raise ValueError("missing request audit")
    raw = response.output.model_dump(mode="json")
    for candidate in raw["candidates"]:
        for canonical, alias in ALIASES.items():
            if candidate["candidate_id"] == alias:
                candidate["candidate_id"] = canonical
    checked = await reports.review(store, json.dumps(raw).encode())
    if mode == "unknown" and (
        len(requests) != 2
        or journal[-1]["status"] != "SAFE_HUMAN_HANDOFF"
        or journal[-1]["repair_error_code"] != "UNKNOWN_REFERENCE"
    ):
        raise ValueError("unresolved invented reference")
    if mode == "gap" and checked["reason"] != "unresolved_evidence":
        raise ValueError("gap lost")
    if mode != "clean" and checked["gate"] is not None:
        raise ValueError("unsafe control")
    return dict(requests=requests, statuses=[e["status"] for e in journal], decision=checked)


async def replay(base: Path) -> Row:
    raw = reports.OUTPUT.read_bytes()
    if await reports.replay(base) != json.loads(raw):
        raise ValueError("original replay drift")
    reference = json.loads(raw)["windows"]
    forbidden = set(reference) | {
        "ground_truth",
        "scenario",
        "unavailable-id",
        "artifacts/",
        "expected_label",
    }
    windows = {}
    for name, prior in reference.items():
        store = restore(base / name, count=11)
        context = build(store)
        clean = await exercise(store, "clean", forbidden)
        expected = prior["controls"].get("decision")
        controls = {}
        if expected:
            if clean["decision"] != expected:
                raise ValueError("report mismatch")
            for mode in ("gap", "unknown"):
                controls[mode] = await exercise(store, mode, forbidden)
        elif clean["decision"]["disposition"] != "HUMAN_HANDOFF":
            raise ValueError("unexpected observation")
        windows[name] = dict(
            context_bytes=size(context),
            context_sha256=fingerprint(context),
            clean=clean,
            controls=controls,
        )
    return dict(
        schema_version="checkout-wire/1.0.0",
        transport="mock",
        profile=PROFILE.value,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        windows=windows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("mock replay drift")
        print("Verified checkout context")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
