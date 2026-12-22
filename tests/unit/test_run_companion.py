import json
from pathlib import Path

import httpx
import pytest
from evaluation.generate_recall_development import generate
from evaluation.recall_protocol import encode, sha
from evaluation.recall_script import respond
from scripts.run_companion import PLAN, batch, protocol, summarize, tasks


@pytest.mark.anyio
async def test_run(tmp_path: Path) -> None:
    data, ev, root = tmp_path / "data", tmp_path / "ev", tmp_path / "run"
    generate(data, ev)
    jobs = tasks(data)
    assert len(jobs) == 60 and sum(t.mode == "baseline" for t in jobs[::2]) == 15
    raw = PLAN.read_bytes()
    assert raw == encode(protocol())
    assert json.loads(raw)["max_requests"] == 360
    count = 0

    def mock(r: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return respond(r)

    transport = httpx.MockTransport(mock)
    args = data, root, sha(raw), "test", transport
    with pytest.raises(ValueError):
        await batch(*args, collect=True)
    rows = await batch(*args)
    n = count
    assert 120 <= n <= 360
    assert await batch(*args) == rows and count == n
    assert await batch(*args, collect=True) == rows
    score = summarize(rows, root, ev / "labels.json")
    assert score["metrics"]["companion"]["calls"]["added"] == 30
    assert score["paired"]["gate_recall"]["ties"] == 18
    assert score["metrics"]["baseline"]["top1"]["total"] == 18
    with pytest.raises(ValueError):
        summarize(rows[:-1], root, ev / "labels.json")
    (root / jobs[0].mode / jobs[0].identity / "events.jsonl").write_bytes(b"")
    with pytest.raises(ValueError):
        await batch(*args)
    assert count == n
