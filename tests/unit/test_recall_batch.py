"""Development-only batch crash, concurrency and audit checks."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from evaluation import recall_batch as batch
from evaluation.generate_recall_development import generate
from evaluation.recall_model_arm import run_case
from evaluation.recall_script import respond

PROTOCOL = "a" * 64


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    path = tmp_path / "runtime"
    generate(path, tmp_path / "evaluator")
    index = json.loads((path / "index.json").read_bytes())[:2]
    (path / "index.json").write_text(json.dumps(index))
    return path


def invoke(dataset: Path, handler: Any = respond, limit: int = 24) -> None:
    asyncio.run(
        batch.execute(
            dataset,
            dataset.parent / "run",
            json.loads((dataset / "index.json").read_bytes()),
            PROTOCOL,
            key="offline",
            transport=httpx.MockTransport(handler),
            request_limit=limit,
        )
    )


def collect(dataset: Path, kind: str = "MOCK") -> list[dict[str, Any]]:
    return batch.collect(
        dataset,
        dataset.parent / "run",
        json.loads((dataset / "index.json").read_bytes()),
        PROTOCOL,
        kind=kind,
    )


def test_order_resume_and_integrity(dataset: Path) -> None:
    invoke(dataset)
    outcomes = collect(dataset)
    assert [r["mode"] for r in outcomes] == [*batch.ORDERS[0], *batch.ORDERS[1]]
    assert all(r["status"] == "SUCCEEDED" for r in outcomes)
    invoke(dataset, lambda _: pytest.fail("replayed"))
    assert collect(dataset) == outcomes
    with pytest.raises(ValueError, match="binding"):
        collect(dataset, "EXTERNAL")
    result = next((dataset.parent / "run").glob("single-agent/*/result.json"))
    result.write_bytes(b"{}")
    with pytest.raises(ValueError, match="changed"):
        invoke(dataset)
    with pytest.raises(ValueError, match="changed"):
        collect(dataset)


@pytest.mark.parametrize("after_result", [False, True])
def test_crash(dataset: Path, monkeypatch: pytest.MonkeyPatch, after_result: bool) -> None:
    original = run_case
    dispatched = []

    async def interrupt(*args: Any, **kwargs: Any) -> None:
        dispatched.append((args[0], args[2]))
        if after_result:
            await original(*args, **kwargs)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(batch, "run_case", interrupt)
        with pytest.raises(InterruptedError):
            invoke(dataset)
    with pytest.raises(ValueError, match="unfinished"):
        collect(dataset)

    async def resume(*args: Any, **kwargs: Any) -> None:
        assert (args[0], args[2]) not in dispatched
        await original(*args, **kwargs)

    monkeypatch.setattr(batch, "run_case", resume)
    invoke(dataset)
    rows = collect(dataset)
    assert len(rows) == 6
    if after_result:
        assert rows[1]["status"] == "SUCCEEDED"
    else:
        assert rows[1]["error_type"] == "INTERRUPTED"


def test_exclusive_writer(dataset: Path) -> None:
    root = dataset.parent / "run"
    root.mkdir()
    with closing(sqlite3.connect(root / "writer.db")) as db:
        db.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            invoke(dataset)
    assert not (root / "batch.db").exists()


def test_preflight(dataset: Path) -> None:
    with pytest.raises(ValueError, match="reservation"):
        invoke(dataset, limit=23)
    last = json.loads((dataset / "index.json").read_bytes())[-1]
    (dataset / "inputs" / (last["instance_id"] + ".json")).write_bytes(b"{}")
    with pytest.raises(ValueError, match="hash"):
        invoke(dataset)
    assert not (dataset.parent / "run").exists()


def test_changed_outcome_status(dataset: Path) -> None:
    invoke(dataset)
    with closing(sqlite3.connect(dataset.parent / "run" / "batch.db")) as db:
        db.execute("UPDATE attempts SET status='INTERRUPTED' WHERE seq=0")
        db.commit()
    with pytest.raises(ValueError, match="changed"):
        collect(dataset)
