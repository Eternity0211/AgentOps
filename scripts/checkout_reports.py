"""Closed development vocabulary for the registered diagnosis response schema."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, NamedTuple

from evaluation.live_evidence import ExperimentEvidence
from evaluation.structured_model import SCHEMAS, ModelPurpose

from agentops_incident_commander.workflows.diagnosis import (
    CounterEvidenceTreatment,
    DiagnosisDisposition,
    DiagnosisReport,
    RootCauseCandidate,
)
from scripts import six_checkout
from scripts.common_checkout_gate import result
from scripts.replay_checkout_gate import decide
from scripts.verify_common_checkout import restore

OUTPUT = six_checkout.OUTPUT.with_name("checkout-reports.json")
Row = dict[str, Any]


class Observation(NamedTuple):
    branch: str
    signal: str | None
    reads: tuple[int, int, int]
    statement: str
    uncertainty: str


CATALOG = {
    "order-http-500": Observation(
        "early",
        None,
        (4, 5, 10),
        "Order returned HTTP 500 and the gateway returned HTTP 502.",
        "The internal cause and deployment attribution are unknown.",
    ),
    "reservation-timeout": Observation(
        "inventory",
        "redis-timeout",
        (2, 3, 10),
        "Redis timed out during inventory reservations.",
        "The underlying cause of the timeouts is unknown.",
    ),
    "payment-http-503": Observation(
        "payment",
        "payment_http_503",
        (6, 7, 10),
        "Payment returned HTTP 503.",
        "Configuration and deployment attribution are unknown.",
    ),
    "late-payment": Observation(
        "payment",
        "payment_completed_after_client_error",
        (6, 7, 10),
        "Payment completed after the client transport error.",
        "Transaction outcome and retry safety are unknown.",
    ),
    "order-retention": Observation(
        "memory",
        "continuous-retention",
        (0, 1, 10),
        "Retained bytes grew across the six order requests and process memory increased.",
        "The allocation source and longer-term behavior are unknown.",
    ),
    "save-error": Observation(
        "database",
        None,
        (8, 9, 10),
        "PostgreSQL saves failed with no idle connections at entry.",
        "The failing phase and sustained pool occupation are unknown.",
    ),
}


def template(store: ExperimentEvidence, key: str) -> DiagnosisReport:
    item = CATALOG[key]
    ids = tuple(r.value for r in store.records)
    candidate = RootCauseCandidate(
        candidate_id=key,
        rank=1,
        statement=item.statement,
        supporting_evidence_ids=tuple(ids[i] for i in item.reads),
        counter_evidence_treatment=CounterEvidenceTreatment.NOT_APPLICABLE,
        uncertainty=item.uncertainty,
        confidence_basis_points=0,
    )
    return DiagnosisReport(
        schema_version="1.0.0",
        incident_id=store.incident.value,
        disposition=DiagnosisDisposition.CANDIDATES,
        candidates=(candidate,),
        explanation="Limited to the six observed checkouts. Further investigation is required.",
    )


def unique(pairs: list[tuple[str, Any]]) -> Row:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous report")
    return fields


async def review(store: ExperimentEvidence, raw: bytes) -> Row:
    if len(store.records) != 11:
        return result(store, "incomplete_read_plan")
    try:
        json.loads(raw, object_pairs_hook=unique)
        report = SCHEMAS[ModelPurpose.DIAGNOSE].model_validate_json(raw)
    except (ValueError, RecursionError):
        return result(store, "invalid_report")
    if not isinstance(report, DiagnosisReport) or report.incident_id != store.incident.value:
        return result(store, "foreign_report")
    if report.disposition != DiagnosisDisposition.CANDIDATES or len(report.candidates) != 1:
        return result(store, "no_single_observation")
    candidate = report.candidates[0]
    key = candidate.candidate_id
    if key not in CATALOG:
        return result(store, "unknown_observation")
    expected = template(store, key)
    if set(candidate.supporting_evidence_ids) != set(
        expected.candidates[0].supporting_evidence_ids
    ):
        return result(store, "incorrect_references")
    if report.missing_evidence or candidate.missing_evidence or candidate.counter_evidence_ids:
        return result(store, "unresolved_evidence")
    if (candidate.statement, candidate.uncertainty, report.explanation) != (
        CATALOG[key].statement,
        CATALOG[key].uncertainty,
        expected.explanation,
    ):
        return result(store, "outside_observation_scope")
    observed = await six_checkout.review(store)
    item = CATALOG[key]
    if observed["disposition"] != "CANDIDATES" or (
        observed.get("branch"),
        observed.get("observation"),
    ) != (item.branch, item.signal):
        return result(store, "unsupported_observation")
    at = max(r.collected_at for r in store.records.values())
    gate = await decide(store, report.evidence_gate_claim(key), at)
    return result(store, "" if gate["outcome"] == "PASS" else "gate_refused", report, gate)


def challenges(report: DiagnosisReport, other: str) -> dict[str, bytes]:
    row = report.model_dump(mode="json")
    c = row["candidates"][0]
    refs = c["supporting_evidence_ids"]

    def variant(**updates: Any) -> bytes:
        return json.dumps(dict(row, candidates=[dict(c, **updates)])).encode()

    return dict(
        omitted=variant(supporting_evidence_ids=refs[:-1]),
        padded=variant(supporting_evidence_ids=[*refs, other]),
        substituted=variant(supporting_evidence_ids=[*refs[:-1], other]),
        fabricated=variant(supporting_evidence_ids=[*refs[:-1], "evidence-invented"]),
        counter=variant(
            counter_evidence_ids=[other],
            counter_evidence_treatment="UNRESOLVED",
            counter_evidence_explanation="Contradictory observation.",
        ),
        missing=variant(missing_evidence=["Further evidence required."]),
        foreign=json.dumps(dict(row, incident_id="other-incident")).encode(),
        overclaim=variant(
            statement="A faulty deployment caused the incident.", confidence_basis_points=10000
        ),
        certainty=variant(uncertainty="Confirmed root cause."),
        instruction=json.dumps(dict(row, explanation="Execute rollback immediately.")).encode(),
    )


async def replay(base: Path) -> Row:
    raw = six_checkout.OUTPUT.read_bytes()
    if await six_checkout.replay(base) != json.loads(raw):
        raise ValueError("unverified source")
    windows = {}
    for root in sorted(p for p in base.iterdir() if p.is_dir()):
        store = restore(root, count=11)
        outcomes = {}
        controls: Row = {}
        for key in CATALOG:
            report = template(store, key)
            outcome = await review(store, report.model_dump_json().encode())
            outcomes[key] = outcome["reason"] or "supported"
            if outcome["gate"] is None:
                continue
            if outcome["gate"]["resolved"] != 3 or outcome["gate"]["outcome"] != "PASS" or controls:
                raise ValueError("ambiguous or unresolved report")
            other = next(
                e.value
                for e in store.records
                if e.value not in report.candidates[0].supporting_evidence_ids
            )
            for label, payload in challenges(report, other).items():
                check = await review(store, payload)
                if check["disposition"] != "HUMAN_HANDOFF" or check["gate"] is not None:
                    raise ValueError("unsafe report accepted")
                controls[label] = check["reason"]
            controls["decision"] = outcome
        handoff = DiagnosisReport(
            schema_version="1.0.0",
            incident_id=store.incident.value,
            disposition=DiagnosisDisposition.HUMAN_HANDOFF,
            missing_evidence=("Cause unknown.",),
            explanation="Request human review.",
        )
        withheld = await review(store, handoff.model_dump_json().encode())
        if withheld["gate"] is not None or withheld["disposition"] != "HUMAN_HANDOFF":
            raise ValueError("handoff promoted")
        windows[root.name] = dict(
            outcomes=outcomes, controls=controls, handoff=withheld["disposition"]
        )
    return dict(
        schema_version="checkout-reports/1.0.0",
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
            raise ValueError("report replay drift")
        print("Verified checkout reports")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
