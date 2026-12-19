from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from evaluation.freeze_synthetic_retrieval import freeze
from evaluation.retrieval_corpus import Corpus
from pydantic import ValidationError

ROOT = Path("evaluation/synthetic_retrieval/v1")


def test_freeze_is_create_only_and_reproducible(tmp_path: Path) -> None:
    output = tmp_path / "copy"
    freeze(output)
    with pytest.raises(FileExistsError):
        freeze(output)
    manifest = json.loads((ROOT / "manifest.json").read_bytes())
    assert manifest["synthetic"] is True
    assert len(manifest["files"]) == 4
    assert (output / "manifest.json").read_bytes() == (ROOT / "manifest.json").read_bytes()
    for name, digest in manifest["files"].items():
        raw = (ROOT / name).read_bytes()
        assert raw == (output / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest


def test_families_templates_and_incidents_are_disjoint() -> None:
    seen: set[str] = set()
    for split in ("development", "holdout"):
        raw = (ROOT / "inputs" / f"{split}.json").read_bytes()
        corpus = Corpus.model_validate_json(raw)
        assert corpus.split == split
        labels = json.loads((ROOT / "evaluator_only" / f"{split}.json").read_bytes())
        assert labels["input_sha256"] == hashlib.sha256(raw).hexdigest()
        judgments = labels["judgments"]
        assert len(corpus.queries) == 28 and len(corpus.histories) == 114
        assert {q.incident_id for q in corpus.queries} == set(judgments)
        assert sum(not x["grades"] for x in judgments.values()) == 8
        families = {x["family"] for x in judgments.values()}
        templates = {x["template"] for x in judgments.values()}
        assert len(families) == 7 and len(templates) == 14
        identifiers = {x.incident_id for x in (*corpus.histories, *corpus.queries)}
        assert len(identifiers) == 142
        keys = families | templates | identifiers
        assert seen.isdisjoint(keys)
        seen.update(keys)
        by_id = {h.incident_id: h for h in corpus.histories}
        for q in corpus.queries:
            grades = judgments[q.incident_id]["grades"]
            assert sorted(grades.values()) in ([], [1, 2, 3])
            for hid in grades:
                h = by_id[hid]
                assert h.tenant == q.tenant and h.confirmed and h.state == "CLOSED"
                assert h.closed_at and h.closed_at < q.observed_at
                assert h.summary != q.symptoms
            traps = [h for h in corpus.histories if h.summary == q.symptoms]
            assert len(traps) == 6
            assert all(h.incident_id not in grades for h in traps)
            assert sum(h.tenant != q.tenant for h in traps) == 3
            assert sum(h.closed_at is None for h in traps) == 2
            assert sum(not h.confirmed for h in traps) == 2
            assert sum(h.closed_at is not None and h.closed_at >= q.observed_at for h in traps) == 2


@pytest.mark.parametrize("mutation", ["grade", "duplicate", "timezone", "closure"])
def test_reject_corrupted_input(mutation: str) -> None:
    data = json.loads((ROOT / "inputs/development.json").read_bytes())
    if mutation == "grade":
        data["queries"][0]["relevance"] = 3
    elif mutation == "duplicate":
        data["queries"].append(data["queries"][0])
    elif mutation == "timezone":
        data["queries"][0]["observed_at"] = "2026-01-01T00:00:00+08:00"
    else:
        data["histories"][0].update(state="CLOSED", closed_at=None)
    with pytest.raises(ValidationError):
        Corpus.model_validate_json(json.dumps(data))
