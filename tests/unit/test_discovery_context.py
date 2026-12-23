import json

import pytest
from scripts.discovery_context import OUT, classify
from scripts.publish_discovery import PUBLIC


def test_source_overlap() -> None:
    claim = dict(
        candidate_id="http-500",
        supporting=["a"],
        counter=["b"],
        missing_count=3,
        missing_topics={"METRICS": 1, "CONFIGURATION": 1, "MIXED": 1},
    )
    row = dict(source="metrics", id="a", summary=json.dumps([dict(service="order")]))
    for ref, state in (("a", "support"), ("b", "counter"), ("c", "uncited")):
        assert classify(claim, [dict(row, id=ref)]) == {
            f"METRICS.{state}": 1,
            "CONFIGURATION.unmapped": 1,
            "MIXED.unmapped": 1,
        }
    values: object
    for values in (
        [dict(service="inventory")],
        [dict(service="order"), dict(service="inventory")],
        {},
    ):
        assert classify(claim, [dict(row, summary=json.dumps(values))])["METRICS.absent"] == 1
    with pytest.raises(ValueError, match="conflicting"):
        classify(dict(claim, counter=["a"]), [row])
    with pytest.raises(ValueError, match="count"):
        classify(dict(claim, missing_count=0), [row])
    with pytest.raises(ValueError, match="invalid topic"):
        classify(dict(claim, missing_topics={"untrusted text": 3}), [row])


def test_public_discovery_context() -> None:
    doc = json.loads(OUT.read_bytes())
    score = json.loads(PUBLIC.read_bytes())
    assert doc["score_sha256"] == score["score_sha256"]
    assert set(doc["arms"]) == set(score["calls"])
    for mode, arm in doc["arms"].items():
        counts = arm["counts"]
        assert counts["cases"] == 30
        assert counts["requests"] == counts["verified_requests"] == score["calls"][mode]["requests"]
        assert counts["cited"] == score["calls"][mode]["citation_occurrences"]
        assert counts["absent_citations"] == counts["gaps_with_failed_reads"] == 0
        assert counts["final_declared_gaps"] == counts["gaps_with_all_records"]
        assert counts["candidate_missing_items"] == sum(arm["final_topics"].values())
        assert counts["gaps_with_script_support_cited"] == counts["final_declared_gaps"]
        assert counts["gaps_with_counter"] == (4 if mode == "survey" else 0)
