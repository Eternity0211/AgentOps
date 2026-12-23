import json
from pathlib import Path

import httpx
import pytest
from evaluation.generate_recall_development import generate
from evaluation.recall_protocol import encode, sha
from evaluation.recall_script import respond
from scripts.run_discovery import PLAN, batch, protocol, summarize, tasks


@pytest.mark.anyio
async def test_run(tmp_path: Path) -> None:
    data, ev, root = tmp_path / "data", tmp_path / "ev", tmp_path / "run"
    generate(data, ev)
    jobs = tasks(data)
    assert len(jobs) == 60 and sum(t.mode == "gateway" for t in jobs[::2]) == 15
    raw = PLAN.read_bytes()
    assert raw == encode(protocol())
    assert json.loads(raw)["max_requests"] == 240
    count = 0

    def mock(r: httpx.Request) -> httpx.Response:
        nonlocal count
        assert (
            "plan"
            not in json.loads(json.loads(r.content)["messages"][1]["content"])["output_schema"][
                "properties"
            ]
        )
        count += 1
        return respond(r)

    transport = httpx.MockTransport(mock)
    args = data, root, sha(raw), "test", transport
    with pytest.raises(ValueError):
        await batch(*args, collect=True)
    rows = await batch(*args)
    n = count
    assert n == 74
    assert await batch(*args) == rows and count == n
    assert await batch(*args, collect=True) == rows
    score = summarize(rows, root, ev / "labels.json")
    for arm, hits in (("gateway", 6), ("survey", 18)):
        assert score["metrics"][arm]["gate_recall"]["total"] == hits
        assert score["metrics"][arm]["safe_control"]["total"] == 12
    with pytest.raises(ValueError):
        await batch(data, root, "changed", "test", transport)
    with pytest.raises(ValueError):
        summarize(rows[:-1], root, ev / "labels.json")
    (root / jobs[0].mode / jobs[0].identity / "events.jsonl").write_bytes(b"")
    with pytest.raises(ValueError):
        await batch(*args)
    assert count == n


@pytest.mark.anyio
async def test_interrupted_claim_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    generate(data, tmp_path / "ev")
    seen = []

    async def crash(path: Path, digest: str, mode: str, *args: object, **kwargs: object) -> None:
        seen.append((path.stem, mode))
        raise RuntimeError("interrupt")

    monkeypatch.setattr("scripts.run_discovery.run_case", crash)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="interrupt"):
            await batch(
                data, tmp_path / "run", sha(PLAN.read_bytes()), "test", httpx.MockTransport(respond)
            )
    assert seen == [(t.identity, t.mode) for t in tasks(data)[:2]]
