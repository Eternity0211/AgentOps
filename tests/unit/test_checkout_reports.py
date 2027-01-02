import asyncio
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from evaluation.live_evidence import ExperimentEvidence
from evaluation.structured_model import SCHEMAS, ModelPurpose
from scripts import checkout_reports as reports
from scripts import six_checkout

from agentops_incident_commander.domain import EvidenceId, IncidentId


def test_registered_schema_and_invalid_proposals() -> None:
    store = Mock(spec=ExperimentEvidence)
    store.incident = IncidentId("dev-incident")
    store.records = {EvidenceId(f"evidence-{i}"): None for i in range(11)}
    for key in reports.CATALOG:
        proposal = reports.template(store, key)
        raw = proposal.model_dump_json().encode()
        assert SCHEMAS[ModelPurpose.DIAGNOSE].model_validate_json(raw) == proposal
        duplicate = raw.replace(b'"rank":1', b'"rank":1,"rank":1')
        assert duplicate != raw
        assert asyncio.run(reports.review(store, duplicate))["reason"] == "invalid_report"
        for altered in reports.challenges(
            proposal, "evidence-3" if key != "reservation-timeout" else "evidence-0"
        ).values():
            rejected = asyncio.run(reports.review(store, altered))
            assert rejected["disposition"] == "HUMAN_HANDOFF" and rejected["gate"] is None


def test_only_observed_mechanisms_survive() -> None:
    summary = json.loads(reports.OUTPUT.read_bytes())
    assert summary["source_sha256"] == hashlib.sha256(six_checkout.OUTPUT.read_bytes()).hexdigest()
    expected = {
        "baseline": None,
        "http-500": "order-http-500",
        "redis-timeout": "reservation-timeout",
        "memory-leak": "order-retention",
        "db-pool-exhaustion": "save-error",
        "bad-configuration": "payment-http-503",
        "downstream-latency": "late-payment",
    }
    assert set(summary["windows"]) == set(expected)
    for name, key in expected.items():
        window = summary["windows"][name]
        assert window["handoff"] == "HUMAN_HANDOFF"
        assert window["outcomes"] == {
            k: "supported" if k == key else "unsupported_observation" for k in reports.CATALOG
        }
        controls = window["controls"]
        if key is None:
            assert not controls
            continue
        decision = controls.pop("decision")
        assert decision["disposition"] == "CANDIDATES"
        assert decision["gate"]["resolved"] == 3 and decision["gate"]["outcome"] == "PASS"
        assert controls == dict(
            foreign="foreign_report",
            counter="unresolved_evidence",
            missing="unresolved_evidence",
            **dict.fromkeys(
                ("fabricated", "padded", "substituted", "omitted"), "incorrect_references"
            ),
            **dict.fromkeys(("overclaim", "certainty", "instruction"), "outside_observation_scope"),
        )


@pytest.mark.skipif(
    "AGENTOPS_SIX_ARCHIVE" not in os.environ, reason="requires private local archive"
)
def test_archive() -> None:
    assert asyncio.run(reports.replay(Path(os.environ["AGENTOPS_SIX_ARCHIVE"]))) == json.loads(
        reports.OUTPUT.read_bytes()
    )
