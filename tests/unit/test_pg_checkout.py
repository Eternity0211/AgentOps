import json
from copy import deepcopy

import pytest
from scripts.capture_pg_checkout import ROOT
from scripts.pg_phase_probe import CASES
from scripts.replay_pg_checkout import OUTPUT, project, replay
from scripts.replay_pg_phases import classify


def test_rollback_and_phase_controls() -> None:
    runs = json.loads(OUTPUT.read_bytes())["runs"]
    assert runs["v1"]["absent"] is None
    assert sum(r["classification"] == "unresolved" for r in runs["v1"]["results"].values()) == 3
    assert runs["v2"]["absent"] == dict.fromkeys(CASES, True)
    expected = ("completed", "pool_wait_timeout", "execute_timeout", "release_timeout")
    for case, label in zip(CASES, expected, strict=True):
        row = runs["v2"]["results"][case]
        assert row["classification"] == classify(row) == label
        assert row["capacity"] == row["size"] == 5 and row["idle"] == 0
        assert row["inserted"] is row["acquired"] is (case != "occupied")
        assert row["http"] == dict(
            gateway=200 if case == "normal" else 502,
            order=200 if case == "normal" else 503,
            inventory=200,
            payment=200,
        )


def test_private_checkout_linkage() -> None:
    if not ROOT.exists() or not (ROOT.parent / "v1").exists():
        pytest.skip("private checkout captures unavailable")
    assert replay() == json.loads(OUTPUT.read_bytes())
    body = json.loads((ROOT / "occupied.json").read_bytes())
    key = json.loads((ROOT / "index.json").read_bytes())["ids"]["occupied"]
    with pytest.raises(ValueError, match="HTTP"):
        project(body, key, 200)
    duplicate = deepcopy(body["batches"][0])
    duplicate["resource"]["attributes"].append(
        dict(key="service.version", value=dict(stringValue="different"))
    )
    with pytest.raises(ValueError, match="conflicting"):
        project(dict(body, batches=[*body["batches"], duplicate]), key, 502)
    spans = [s for b in body["batches"] for scope in b["scopeSpans"] for s in scope["spans"]]
    (save,) = [s for s in spans if s["name"] == "postgres.save_order"]
    (probe,) = [a for a in save["attributes"] if a["key"] == "db.probe.acquired"]
    probe["value"]["boolValue"] = True
    assert project(body, key, 502)["classification"] == "unresolved"
    save["parentSpanId"] = save["spanId"]
    with pytest.raises(ValueError, match="unbound database"):
        project(body, key, 502)
