"""Evaluator-only acquisition of the pinned RCAEval RE2 telemetry."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import pyarrow.parquet as pq  # type: ignore[import-untyped]
from pydantic import Field

from evaluation.rcaeval_contract import StrictModel, _sha256, load_protocol

REVISION = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
INDEX_SHA256 = "ec0008c90d0c97076bc98370ac824c3c5a49be95d00bd6d6044ea8061861d271"
SOURCE = "https://huggingface.co/datasets/phamquiluan/RCAEval/resolve/" + REVISION
TREE = "https://huggingface.co/api/datasets/phamquiluan/RCAEval/tree/" + REVISION


class SourceCase(StrictModel):
    case: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    dataset: Literal["RE2-OB", "RE2-TT"]
    has_logs: bool
    has_traces: bool


class Receipt(StrictModel):
    schema_version: Literal["rcaeval-download/1.0.0"]
    revision: str
    index_sha256: str
    cases: Literal[180]
    verified_files: Literal[539]
    telemetry_bytes: int
    bindings_sha256: str


def _get(url: str, limit: int) -> bytes:
    for attempt in range(3):
        try:
            with urlopen(url, timeout=45) as response:
                data: bytes = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("source exceeds byte bound")
            return data
        except (URLError, TimeoutError, ConnectionError) as error:
            if isinstance(error, HTTPError) and error.code not in {408, 429, 500, 502, 503, 504}:
                raise
            if attempt == 2:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def _verified_file(target: Path, url: str, size: int, digest: str) -> None:
    if target.is_symlink():
        raise ValueError("source cache cannot contain symlinks")
    if target.exists():
        if not target.is_file() or target.stat().st_size != size or _sha256(target) != digest:
            raise ValueError("cached source differs from pin")
        return
    data = _get(url, size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("download differs from pin")
    with NamedTemporaryFile(dir=target.parent, delete_on_close=False) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        target.hardlink_to(stream.name)


def _fetch_case(root: Path, item: SourceCase) -> list[tuple[str, int, str]]:
    directory = root / item.case
    if directory.is_symlink():
        raise ValueError("source directory cannot be a symlink")
    directory.mkdir(exist_ok=True)
    entries = json.loads(_get(f"{TREE}/{item.case}", 100_000))
    names = ["metrics.parquet"]
    if item.has_logs:
        names.append("logs.parquet")
    if item.has_traces:
        names.append("traces.parquet")
    bindings = []
    for name in names:
        relative = f"{item.case}/{name}"
        matches = [entry for entry in entries if entry["path"] == relative]
        if len(matches) != 1:
            raise ValueError("missing or ambiguous pinned path")
        entry = matches[0]
        size = entry["size"]
        digest = entry["lfs"]["oid"]
        if (
            type(size) is not int
            or not 0 < size <= 512 * 1024**2
            or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest)
        ):
            raise ValueError("invalid pinned object metadata")
        _verified_file(directory / name, f"{SOURCE}/{relative}", size, digest)
        bindings.append((relative, size, digest))
    if {p.name for p in directory.iterdir()} != set(names):
        raise ValueError("unexpected source cache entry")
    return bindings


def acquire(root: Path) -> Receipt:
    pin = load_protocol().source
    if (pin.revision, pin.index_sha256) != (REVISION, INDEX_SHA256):
        raise ValueError("unsupported source pin")
    telemetry = root / "telemetry"
    if root.is_symlink() or telemetry.is_symlink():
        raise ValueError("source root cannot be a symlink")
    telemetry.mkdir(parents=True, exist_ok=True)
    index = root / pin.index_path
    _verified_file(index, f"{SOURCE}/{pin.index_path}", 31_157, INDEX_SHA256)
    rows = pq.read_table(index, columns=list(SourceCase.model_fields)).to_pylist()
    cases = [
        SourceCase.model_validate(row) for row in rows if row["dataset"] in {"RE2-OB", "RE2-TT"}
    ]
    if (
        len({item.case for item in cases}) != 180
        or sum(item.dataset == "RE2-OB" for item in cases) != 90
        or len(cases) != 180
        or not all(item.has_traces for item in cases)
        or sum(not item.has_logs for item in cases) != 1
    ):
        raise ValueError("source split or availability differs from pin")
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = pool.map(lambda item: _fetch_case(telemetry, item), cases)
        bindings = sorted(binding for group in groups for binding in group)
    if len(bindings) != 539:
        raise ValueError("incomplete file census")
    return Receipt(
        schema_version="rcaeval-download/1.0.0",
        revision=REVISION,
        index_sha256=INDEX_SHA256,
        cases=180,
        verified_files=539,
        telemetry_bytes=sum(size for _, size, _ in bindings),
        bindings_sha256=hashlib.sha256(
            json.dumps(bindings, separators=(",", ":")).encode()
        ).hexdigest(),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    if args.receipt.exists():
        raise FileExistsError("receipt already exists")
    receipt = acquire(args.cache)
    with args.receipt.open("x", encoding="utf-8", newline="\n") as output:
        output.write(receipt.model_dump_json(indent=2) + "\n")


if __name__ == "__main__":
    main()
