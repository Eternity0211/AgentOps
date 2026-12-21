"""Offline controls for the committed recall protocol."""

import json
import subprocess

import pytest
from evaluation import recall_protocol as protocol
from evaluation.recall_model_arm import Recorder
from evaluation.structured_model import ModelPurpose


def test_protocol_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = protocol.PLAN.read_bytes()
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: raw)
    digest, pins = protocol.verify()
    assert digest == protocol.sha(raw) and len(pins["index"]) == 200
    budget = json.loads(raw)["budget"]
    assert budget["requests"] == 2400 and budget["estimated_reservation_nanousd"] == 53084160000
    previous = json.loads(protocol.PLAN.with_name("protocol-v1.json").read_bytes())
    current = json.loads(raw)
    for key, value in previous.items():
        if key not in ("schema_version", "source_tree_sha256"):
            assert current[key] == value
    monkeypatch.setattr(protocol, "contract", lambda: {"drift": True})
    with pytest.raises(ValueError, match="drift"):
        protocol.verify()


def test_reject_uncommitted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"{}")
    with pytest.raises(ValueError, match="drift"):
        protocol.verify()


def test_dispatch_requires_specific_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protocol, "verify", lambda: ("a" * 64, {"index": []}))
    monkeypatch.setattr(protocol, "schedule", lambda *args: [None] * 600)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for approval in (None, "b" * 64):
        with pytest.raises(ValueError, match="authorization"):
            protocol.run("dispatch", approval)


def test_oversize_before_dispatch() -> None:
    with pytest.raises(ValueError, match="byte reservation"):
        Recorder.request_payload(
            ModelPurpose.PLAN, {"incident_id": "incident-1", "alert": "a" * 65536}
        )
