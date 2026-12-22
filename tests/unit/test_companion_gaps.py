import json
from pathlib import Path

import pytest
from evaluation.recall_protocol import sha
from scripts.companion_gaps import OUT, coverage, observations, outcome
from scripts.publish_companion import PUBLIC


def test_binding(tmp_path: Path) -> None:
    blobs = tmp_path / "blobs"
    blobs.mkdir()
    raw = b'{"summary":"[]"}'
    path = blobs / "blob"
    path.write_bytes(raw)
    artifact = dict(id={"value": "artifact"}, content_hash={"value": sha(raw)})
    evidence = dict(
        id={"value": "ev"},
        tenant_id={"value": "local-evaluation"},
        incident_id={"value": "case"},
        artifact_id=artifact["id"],
        content_hash=artifact["content_hash"],
        source_type="LOG",
        prompt_injection_status="NONE",
    )
    records = tmp_path / "evidence-records.json"
    records.write_text(json.dumps([dict(evidence=evidence, artifact=artifact)]), encoding="utf-8")
    rounds = [dict(candidates=[dict(cited=["ev"])])]
    assert observations(tmp_path, "case", rounds) == [dict(id="ev", source="logs", summary="[]")]
    with pytest.raises(ValueError, match="binding"):
        observations(tmp_path, "foreign", rounds)
    later = dict(candidates=[dict(cited=["ev", "later"])])
    with pytest.raises(ValueError, match="round mismatch"):
        observations(tmp_path, "case", [*rounds, later])
    second = tmp_path / "evidence-records-1.json"
    second.write_bytes(records.read_bytes())
    with pytest.raises(ValueError, match="binding"):
        observations(tmp_path, "case", [*rounds, later])
    evidence["id"] = {"value": "later"}
    second.write_text(json.dumps([dict(evidence=evidence, artifact=artifact)]), encoding="utf-8")
    assert len(observations(tmp_path, "case", [*rounds, later])) == 2
    with pytest.raises(ValueError, match="citation"):
        observations(tmp_path, "case", [later, *rounds])
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="blob"):
        observations(tmp_path, "case", [*rounds, later])


def test_signals() -> None:
    metric = dict(id="a", source="metrics", summary='[{"service":"order","db_pool_waiters":1}]')
    log = dict(
        id="b", source="logs", summary='[{"service":"order","event":"db_pool_acquire_timeout"}]'
    )
    assert coverage([metric, log], "x", "db-pool-exhaustion") == "script_supported"
    assert coverage([metric, log], "x", "memory-leak") == "missing_memory_trace"
    assert coverage([metric, log], "x", "redis-timeout") == "neither"
    assert coverage([log], "x", "http-500") == "logs_only"
    assert coverage([metric], "x", "http-500") == "metrics_only"
    assert outcome(dict(status="SUCCEEDED"), True, "http-500") == "fallback"


def test_totals() -> None:
    audit = json.loads(OUT.read_bytes())
    published = json.loads(PUBLIC.read_bytes())
    assert audit["manifests"] == 72 and audit["verified_citations"] == 73
    assert audit["faults"]["companion"]["passed"] == {"script_supported": 1}
    assert audit["faults"]["baseline"]["no_candidate"]["neither"] == 9
    assert audit["faults"]["baseline"]["declared_gap"] == {"script_supported": 5}
    assert audit["score_sha256"] == published["score_sha256"]
    for mode, metrics in published["metrics"].items():
        counts = {k: sum(v.values()) for k, v in audit["faults"][mode].items()}
        assert sum(counts.values()) == 18
        assert counts.get("passed", 0) == metrics["gate_recall"]["total"]
        assert counts.get("passed", 0) + counts.get("declared_gap", 0) == metrics["top1"]["total"]
        assert counts["fallback"] == metrics["calls"]["fallback"]
