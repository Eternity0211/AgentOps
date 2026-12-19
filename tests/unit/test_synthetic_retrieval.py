from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from evaluation.retrieval_corpus import Corpus, History, Observation
from evaluation.run_synthetic_retrieval import (
    ROOT,
    Hit,
    Method,
    eligible,
    frozen_bytes,
    lexical,
    publish,
    retrieve,
    run,
)
from evaluation.score_synthetic_retrieval import quality, score
from pydantic import ValidationError

METHOD = Method(name="lexical", threshold=0.15, lexical_weight=1.0)
RAW = frozen_bytes(ROOT, "inputs/development.json")
CORPUS = Corpus.model_validate_json(RAW)


def test_retrieval_has_no_judgment_dependency(tmp_path: Path) -> None:
    (tmp_path / "inputs").mkdir()
    (tmp_path / "manifest.json").write_bytes((ROOT / "manifest.json").read_bytes())
    source = tmp_path / "inputs/development.json"
    source.write_bytes(RAW)
    result = run(frozen_bytes(tmp_path, "inputs/development.json"), METHOD, lexical)
    output = tmp_path / "ranking.json"
    publish(output, result)
    with pytest.raises(FileExistsError):
        publish(output, result)
    assert all(
        key not in output.read_text()
        for key in ("family", "template", "grades", "summary", "symptoms")
    )
    report = score(ROOT, "development", output.read_bytes())
    assert (report.answerable, report.empty, report.failures) == (20, 8, 0)
    assert report.safety_passed
    assert report.mean.recall_5 == pytest.approx(26 / 60)
    assert report.mean.hit_3 == 1 and report.mean.mrr == 1
    assert report.abstention_rate == 1 and report.false_match_rate == 0
    assert report.context_bytes.p95 >= report.context_bytes.median > 0
    assert report.latency_ns.p95 >= report.latency_ns.median >= 0
    source.write_bytes(RAW.replace(b"orders", b"secret label"))
    with pytest.raises(ValueError, match="artifact drift"):
        frozen_bytes(tmp_path, "inputs/development.json")


def test_cutoffs_and_graded_gain() -> None:
    m = quality((0, 2, 0, 3, 1), [3, 2, 1])
    assert m.recall_3 == pytest.approx(1 / 3) and m.recall_5 == 1
    assert m.hit_3 == m.hit_5 == 1 and m.mrr == 0.5
    ideal = 7 + 3 / math.log2(3) + 0.5
    assert m.ndcg_5 == pytest.approx(
        (3 / math.log2(3) + 7 / math.log2(5) + 1 / math.log2(6)) / ideal
    )
    assert quality((0, 0, 0, 1), [1]).hit_3 == 0


def test_failed_queries_do_not_earn_abstention_credit() -> None:
    def timeout(_: Observation, __: tuple[History, ...]) -> tuple[Hit, ...]:
        raise TimeoutError

    report = score(ROOT, "development", run(RAW, METHOD, timeout).model_dump_json().encode())
    assert report.failures == 28
    assert report.false_match_rate == report.abstention_rate == report.mean.mrr == 0
    permissive = METHOD.model_copy(update={"threshold": 0.0})
    full = score(ROOT, "development", run(RAW, permissive, lexical).model_dump_json().encode())
    assert full.false_match_rate == 1 and full.abstention_rate == 0


@pytest.mark.parametrize(
    "defect",
    ["tenant", "future", "boundary", "unconfirmed", "open", "current", "unknown", "duplicate"],
)
def test_filter_before_ranking_and_deny_forged_results(defect: str) -> None:
    q = CORPUS.queries[0]
    clean = next(h for h in CORPUS.histories if eligible(q, h))
    changes: dict[str, dict[str, object]] = {
        "tenant": {"tenant": "shop-a" if q.tenant == "shop-b" else "shop-b"},
        "future": {"closed_at": q.observed_at.replace(year=2027)},
        "boundary": {"closed_at": q.observed_at},
        "unconfirmed": {"confirmed": False},
        "open": {"state": "RESOLVED", "closed_at": None},
        "current": {"incident_id": q.incident_id},
    }
    bad = clean.model_copy(update=changes.get(defect, {}))

    def forged(_: Observation, pool: tuple[History, ...]) -> tuple[Hit, ...]:
        assert len(pool) == int(defect in {"unknown", "duplicate"})
        hit = Hit(incident_id="f" * 20 if defect == "unknown" else bad.incident_id, score=0.01)
        return (hit, hit) if defect == "duplicate" else (hit,)

    prediction = retrieve(q, (bad,), METHOD, forged)
    assert (
        prediction.failure == "UNSAFE_RANKING"
        and not prediction.hits
        and not prediction.context_bytes
    )


@pytest.mark.parametrize("defect", ["missing", "duplicate", "label", "foreign", "bytes", "hash"])
def test_scoring_revalidates_sealed_ranking(defect: str) -> None:
    data = run(RAW, METHOD, lexical).model_dump(mode="json")
    predictions = data["predictions"]
    if defect == "missing":
        predictions.pop()
    elif defect == "duplicate":
        predictions[1] = predictions[0]
    elif defect == "label":
        predictions[0]["family"] = "forbidden"
    elif defect == "foreign":
        q = CORPUS.queries[0]
        other = next(h for h in CORPUS.histories if h.tenant != q.tenant)
        predictions[0]["hits"] = [{"incident_id": other.incident_id, "score": 1.0}]
    elif defect == "bytes":
        predictions[0]["context_bytes"] += 1
    else:
        data["input_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        score(ROOT, "development", json.dumps(data).encode())


def test_method_weight_cannot_mislabel_vector_arm() -> None:
    with pytest.raises(ValidationError):
        Method(name="pgvector", threshold=0.1, lexical_weight=1.0)


def test_published_development_smoke_replays() -> None:
    archive = Path("evaluation/results/synthetic-retrieval/v1/development-smoke")
    raw = (archive / "ranking.json").read_bytes()
    replay = score(ROOT, "development", raw)
    assert replay.model_dump(mode="json") == json.loads((archive / "score.json").read_bytes())
    assert replay.failures == 0 and replay.safety_passed
    actual = run(RAW, METHOD, lexical)
    published = json.loads(raw)
    for prediction, old in zip(actual.predictions, published["predictions"], strict=True):
        assert prediction.model_dump(mode="json", exclude={"latency_ns"}) == {
            key: value for key, value in old.items() if key != "latency_ns"
        }
