import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from evaluation.live_evidence import ExperimentEvidence
from scripts import check_reservation_reports as redis
from scripts import check_retention_reports as mem
from scripts import replay_reservation_gate as archive
from scripts.structured_hypothesis import Proposal, parse, review

from agentops_incident_commander.workflows.diagnosis import (
    DiagnosisReport,
    diagnosis_report_fingerprint,
)

REDIS = dict(service="inventory", mechanism="redis-timeout")
MEMORY = dict(service="order", mechanism="continuous-retention")


def encode(report: DiagnosisReport, scope: dict[str, str]) -> bytes:
    data = report.model_dump(mode="json")
    candidate = data["candidates"][0]
    for key in ("rank", "statement", "candidate_id"):
        del candidate[key]
    return json.dumps(
        dict(
            **candidate,
            incident_id=report.incident_id,
            report_gaps=report.missing_evidence,
            explanation=report.explanation,
            schema_version="structured-hypothesis/1.0.0",
            hypothesis=scope,
        )
    ).encode()


@pytest.mark.parametrize("scope", [MEMORY, REDIS])
def test_structured_contract(scope: dict[str, str]) -> None:
    data = dict(
        schema_version="structured-hypothesis/1.0.0",
        incident_id="incident-1",
        hypothesis=scope,
        supporting_evidence_ids=["one", "two", "three"],
        counter_evidence_ids=[],
        counter_evidence_treatment="NOT_APPLICABLE",
        counter_evidence_explanation=None,
        missing_evidence=[],
        report_gaps=[],
        confidence_basis_points=5000,
        uncertainty="Limited",
        explanation="Observation",
    )
    raw = json.dumps(data).encode()
    report = parse(raw).report()
    with pytest.raises(ValueError, match="duplicate"):
        parse(raw.replace(b'"service":', b'"service": "gateway", "service":'))
    assert report.candidates[0].statement == (mem.STATEMENT if scope == MEMORY else redis.STATEMENT)
    for change in (
        dict(hypothesis=dict(scope, service="gateway")),
        dict(hypothesis=dict(scope, mechanism="deployment")),
        dict(statement="Rollback"),
        dict(candidate_id="foreign"),
        dict(rank=2),
        dict(supporting_evidence_ids=["one", "one"]),
        dict(counter_evidence_ids=["one"]),
        dict(confidence_basis_points=True),
        dict(schema_version="2.0"),
    ):
        with pytest.raises(ValueError):
            Proposal.model_validate_json(json.dumps({**data, **change})).report()


async def verify(
    store: ExperimentEvidence,
    at: datetime,
    scope: dict[str, str],
    reports: dict[str, DiagnosisReport],
    expected: dict[str, Any],
) -> None:
    assert set(reports) == set(expected)
    for key, report in reports.items():
        raw = encode(report, scope)
        result = await review(store, raw, at)
        assert (
            result["report_sha256"]
            == diagnosis_report_fingerprint(report).value
            == expected[key]["report_sha256"]
        )
        assert result["refusals"] == expected[key]["refusals"]
        if expected[key]["checked"] == "WITHHELD":
            assert result["gate"] is None
        else:
            assert result["gate"]["decision_sha256"] == expected[key]["decision_sha256"]
        changed = json.loads(raw)
        changed["explanation"] = "A different description of the same observed interval"
        altered = await review(store, json.dumps(changed).encode(), at)
        assert result["report_sha256"] != altered["report_sha256"]
        assert result["gate"] == altered["gate"] and result["refusals"] == altered["refusals"]
    raw = encode(next(iter(reports.values())), scope)
    for when in (at - timedelta(minutes=5), at + timedelta(hours=1)):
        assert (await review(store, raw, when))["gate"] is None
    foreign = json.loads(raw)
    foreign["hypothesis"] = REDIS if scope == MEMORY else MEMORY
    assert (await review(store, json.dumps(foreign).encode(), at))["refusals"] == [
        "unbound_hypothesis"
    ]


@pytest.mark.anyio
async def test_reservation_reports() -> None:
    manifest = json.loads(archive.PUBLIC.read_bytes())
    expected = json.loads(redis.OUTPUT.read_bytes())
    for path in (mem.ROOT / "artifacts/reservation-gate").glob("*/summary.json"):
        if json.loads(path.read_bytes()) == manifest:
            for name in archive.WINDOWS:
                store, at, _ = archive.restore(
                    path.parent / name, archive.interval(name), manifest["windows"][name]["sha256"]
                )
                await verify(
                    store, at, REDIS, redis.proposals(store), expected["windows"][name]["cases"]
                )
            return
    pytest.skip("private reservation capture unavailable")


@pytest.mark.anyio
async def test_memory_reports() -> None:
    root = mem.ROOT / "artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0"
    if not root.exists():
        pytest.skip("private retention capture unavailable")
    expected = json.loads(mem.OUTPUT.read_bytes())
    assert await mem.replay(root) == expected
    for index, pair in enumerate(expected["pairs"], 1):
        folder = root / f"pair-{index}"
        summary = json.loads((folder / "summary.json").read_bytes())
        for arm, cases in pair.items():
            store, at = mem.restore(folder / summary[arm]["incident"])
            await verify(store, at, MEMORY, mem.proposals(store), cases)
