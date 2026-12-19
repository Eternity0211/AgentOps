from __future__ import annotations

import hashlib
import json
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import pytest
from evaluation import fetch_rcaeval as fetch


def test_acquisition_checks_every_binding_and_resumes_without_payload_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Cases:
        def to_pylist(self) -> list[dict[str, object]]:
            return [
                {
                    "dataset": "RE2-OB" if index < 90 else "RE2-TT",
                    "case": f"private_{index}",
                    "has_logs": index != 179,
                    "has_traces": True,
                }
                for index in range(180)
            ]

    payload = b"telemetry"
    digest = hashlib.sha256(payload).hexdigest()
    downloads: list[str] = []

    def get(url: str, limit: int) -> bytes:
        assert fetch.REVISION in url
        case = url.rsplit("/", 1)[1]
        if url.startswith(fetch.TREE + "/"):
            return json.dumps(
                [
                    {"path": f"{case}/{name}", "size": len(payload), "lfs": {"oid": digest}}
                    for name in (
                        "metrics.parquet",
                        "logs.parquet",
                        "traces.parquet",
                        "inject_time.txt",
                    )
                ]
            ).encode()
        assert url.startswith(fetch.SOURCE + "/") and url.endswith(".parquet")
        assert limit == len(payload)
        downloads.append(url)
        return payload

    def verified(target: Path, url: str, size: int, expected: str) -> None:
        if target.name == "cases.parquet":
            assert size == 31157 and expected == fetch.INDEX_SHA256
            return
        original(target, url, size, expected)

    original = fetch._verified_file
    monkeypatch.setattr(fetch, "_verified_file", verified)
    monkeypatch.setattr(fetch, "_get", get)
    monkeypatch.setattr("evaluation.fetch_rcaeval.pq.read_table", lambda *args, **kwargs: Cases())
    receipt = fetch.acquire(tmp_path)
    assert receipt.telemetry_bytes == 539 * len(payload)
    assert len(set(downloads)) == len(downloads) == 539
    assert "private_" not in receipt.model_dump_json()
    assert not (tmp_path / "telemetry/private_179/logs.parquet").exists()
    downloads.clear()
    assert fetch.acquire(tmp_path) == receipt
    assert downloads == []
    cached = tmp_path / "telemetry/private_0/metrics.parquet"
    cached.write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError, match="cached source"):
        fetch.acquire(tmp_path)
    assert downloads == []


def test_bad_index_never_published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "_get", lambda url, limit: b"x" * limit)
    with pytest.raises(ValueError, match="download differs"):
        fetch.acquire(tmp_path)
    assert not (tmp_path / "cases.parquet").exists()


@pytest.mark.parametrize("status,attempts", [(403, 1), (404, 1), (429, 3), (503, 3)])
def test_only_transient_failures_retry(
    status: int, attempts: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def unavailable(url: str, timeout: int) -> None:
        calls.append(timeout)
        raise HTTPError(url, status, "test", Message(), None)

    monkeypatch.setattr(fetch, "urlopen", unavailable)
    monkeypatch.setattr("evaluation.fetch_rcaeval.time.sleep", lambda _: None)
    with pytest.raises(HTTPError):
        fetch._get(fetch.SOURCE, 100)
    assert calls == [45] * attempts


def test_unexpected_metadata_refuses_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = fetch.SourceCase(case="private", dataset="RE2-OB", has_logs=True, has_traces=True)
    calls = []

    def metadata(url: str, limit: int) -> bytes:
        calls.append(url)
        return b'[{"path":"other/metrics.parquet"}]'

    monkeypatch.setattr(fetch, "_get", metadata)
    with pytest.raises(ValueError, match="ambiguous pinned path"):
        fetch._fetch_case(tmp_path, item)
    assert calls == [fetch.TREE + "/private"]
