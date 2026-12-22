import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation.recall_script import respond
from evaluation.structured_model import ModelPurpose
from scripts.companion_context import OUT, final_support, matches
from scripts.develop_read_groups import DevelopmentRecorder
from scripts.publish_companion import PUBLIC


def test_request_integrity(tmp_path: Path) -> None:
    def transport(request: httpx.Request) -> httpx.Response:
        response = respond(request).json()
        if "repair" not in json.loads(json.loads(request.content)["messages"][1]["content"]):
            response["choices"][0]["message"]["content"] = "{}"
        return httpx.Response(200, json=response)

    context: dict[str, Any] = dict(
        incident_id="development", alert="checkout", observations=[], evidence_ids=[]
    )
    model = DevelopmentRecorder(tmp_path, httpx.MockTransport(transport))
    model.invoke(ModelPurpose.DIAGNOSE, context)
    events = [e for e in model.events if e.get("status") in ("FAILED", "SUCCEEDED")]
    assert len(events) == 2 and matches(context, events)
    assert not matches(dict(context, alert="different"), events)
    assert not matches(context, [events[0], dict(events[1], request_hash="0" * 64)])
    with pytest.raises(ValueError, match="unbound"):
        matches(context, [events[0], dict(events[1], original_request_hash="0" * 64)])
    with pytest.raises(ValueError, match="order"):
        matches(context, events[::-1])


def test_published_context() -> None:
    audit = json.loads(OUT.read_bytes())
    aggregate = json.loads(PUBLIC.read_bytes())
    assert audit["score_sha256"] == aggregate["score_sha256"]
    assert set(audit["arms"]) == set(aggregate["calls"])
    for mode, row in audit["arms"].items():
        assert row["cases"] == 30
        assert row["rounds"] == row["verified_rounds"]
        assert row["requests"] == row["verified_requests"] == row["rounds"] + row["repairs"]
        assert row["cited"] == aggregate["calls"][mode]["citation_occurrences"]
        assert row["absent_citations"] == row["excluded_evidence_ids"] == 0
        assert (
            row["excluded_compact_fact_evidence_ids"]
            == row["temporally_excluded_evidence_ids"]
            == 0
        )
        assert row["final_declared_gaps"] == row["gaps_with_all_records"]
        assert row["gaps_with_failed_reads"] == 0

        assert row["gaps_with_script_support_cited"] == row["final_declared_gaps"]
        assert row["candidate_missing_items"] >= row["final_declared_gaps"]
        assert row["gaps_with_counter"] == 2


def test_final_support() -> None:
    context = dict(
        incident_id="local",
        evidence_ids=["m", "l"],
        observations=[
            dict(id="m", source="metrics", summary='[{"service":"order","db_pool_waiters":2}]'),
            dict(
                id="l",
                source="logs",
                summary='[{"service":"order","event":"db_pool_acquire_timeout"}]',
            ),
        ],
    )
    cause = "db-pool-exhaustion"
    decision = dict(candidate_id=cause, cited=["m", "l"], reasons=["MISSING_EVIDENCE_DECLARED"])
    report = dict(report_hash="hash", missing_count=0, candidates=[decision])
    claim = dict(candidate_id=cause, supporting=["m"], counter=["l"], missing_count=2)
    journal = dict(report_hash="hash", missing_count=0, candidates=[claim])
    counts = final_support(context, report, journal)
    assert counts["gaps_with_script_support_cited"] == counts["gaps_with_report_gap"] == 0
    assert counts["candidate_missing_items"] == 2
    assert counts["gaps_with_counter"] == 1
    both = dict(claim, supporting=["m", "l"], counter=[])
    assert (
        final_support(context, report, dict(journal, candidates=[both]))[
            "gaps_with_script_support_cited"
        ]
        == 1
    )
    for invalid in (
        dict(claim, missing_count=0),
        dict(claim, counter=["m", "l"]),
        dict(claim, candidate_id="http-500"),
    ):
        with pytest.raises(ValueError, match="candidate"):
            final_support(context, report, dict(journal, candidates=[invalid]))
    with pytest.raises(ValueError, match="candidate"):
        final_support(dict(context, evidence_ids=["m"]), report, journal)
    with pytest.raises(ValueError, match="unbound"):
        final_support(context, report, dict(journal, report_hash="changed"))
