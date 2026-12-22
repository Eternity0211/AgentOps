"""No private charges in tests. Exercise ambiguous billing allocations."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from evaluation.recall_batch import GRAPH, SINGLE
from evaluation.reconcile_billing import Call, Invoice, Line, Scope, Usage
from scripts.recall_billing import COMPANION_PIN, PIN, reconcile

DIGEST = "a" * 64
START = datetime(2026, 1, 1, tzinfo=UTC)
SCOPE = Scope(
    archive_sha256=DIGEST,
    account_sha256="b" * 64,
    start=START,
    end=START + timedelta(hours=1),
    provider="deepseek",
    currency="USD",
)
COMMON = Usage(request_hash="c" * 64, input_tokens=100, output_tokens=10)
OTHER = Usage(request_hash="c" * 64, input_tokens=100, output_tokens=11)
CALLS = [Call(SINGLE, COMMON, False), Call(GRAPH, COMMON, True), Call(GRAPH, OTHER, False)]


def invoice(amounts: tuple[int, ...]) -> Invoice:
    lines = tuple(
        Line(
            **call.usage.model_dump(),
            charged_at=START,
            amount_nanousd=amount,
            line_sha256=f"{i:064x}",
        )
        for i, (call, amount) in enumerate(zip(CALLS, amounts, strict=True))
    )
    return Invoice(
        schema_version="fc8-invoice/1.0.0",
        scope=SCOPE,
        source_sha256="d" * 64,
        total_nanousd=sum(amounts),
        lines=lines[::-1],
    )


def test_bounds() -> None:
    result = reconcile(DIGEST, CALLS, SCOPE, invoice((7, 1, 3)))
    assert result["arms"][GRAPH]["provider_nanousd"] is None
    assert result["arms"][GRAPH]["bounds_nanousd"] == [4, 10]
    assert result["arms"][SINGLE]["bounds_nanousd"] == [1, 7]
    assert result["statement"]["graph_minus_single_nanousd"] == [-3, 9]
    assert result["statement"]["covered_nanousd"] == 11
    assert result["arms"][GRAPH]["failed"] == 1


def test_equal_amounts() -> None:
    result = reconcile(DIGEST, CALLS, SCOPE, invoice((7, 7, 3)))
    assert result["arms"][GRAPH]["provider_nanousd"] == 10
    assert result["arms"][SINGLE]["provider_nanousd"] == 7
    assert result["statement"]["graph_minus_single_nanousd"] == [3, 3]


def test_partial_and_scope() -> None:
    inv = invoice((7, 1, 3))
    short = inv.model_copy(update={"lines": inv.lines[:-1], "total_nanousd": 4})
    result = reconcile(DIGEST, CALLS, SCOPE, short)
    assert result["arms"][GRAPH]["bounds_nanousd"] is None
    assert result["statement"]["uncovered_requests"] == 2
    assert result["statement"]["unmatched_nanousd"] == 1
    assert result["statement"]["graph_minus_single_nanousd"] is None
    with pytest.raises(ValueError):
        reconcile("f" * 64, CALLS, SCOPE, inv)
    with pytest.raises(ValueError):
        reconcile(DIGEST, CALLS, SCOPE, inv.model_copy(update={"total_nanousd": 0}))


def test_public_inventory() -> None:
    pinned = json.loads(PIN.read_bytes())
    assert pinned["statement"] is None
    assert sum(a["requests"] for a in pinned["arms"].values()) == 938
    assert sum(a["ambiguous_with_usage"] for a in pinned["arms"].values()) == 36
    assert all(a["bounds_nanousd"] is None for a in pinned["arms"].values())


def test_companion_invoice() -> None:
    calls = [Call("baseline" if c.arm == SINGLE else "companion", c.usage, c.failed) for c in CALLS]
    inv = invoice((7, 1, 3))
    result = reconcile(DIGEST, calls, SCOPE, inv, companion=True)
    assert result["statement"]["companion_minus_baseline_nanousd"] == [-3, 9]
    assert result["arms"]["baseline"]["bounds_nanousd"] == [1, 7]
    short = inv.model_copy(update={"lines": inv.lines[:-1], "total_nanousd": 4})
    partial = reconcile(DIGEST, calls, SCOPE, short, companion=True)
    assert partial["statement"]["companion_minus_baseline_nanousd"] is None
    with pytest.raises(ValueError):
        reconcile(DIGEST, calls, SCOPE, inv)
    with pytest.raises(ValueError):
        reconcile("e" * 64, calls, SCOPE, inv, companion=True)


def test_companion_census() -> None:
    actual = json.loads(COMPANION_PIN.read_bytes())
    aggregate = json.loads(COMPANION_PIN.with_name("companion-result.json").read_bytes())
    assert actual["archive_sha256"] != json.loads(PIN.read_bytes())["archive_sha256"]
    assert actual["statement"] is None
    assert set(actual["arms"]) == {"baseline", "companion"}
    for arm, counts in actual["arms"].items():
        published = aggregate["calls"][arm]
        assert counts["requests"] == published["requests"] == published["with_usage"]
        assert counts["failed"] == sum(published["failed_calls"].values())
        assert counts["ambiguous_with_usage"] == 4
        assert counts["bounds_nanousd"] is counts["provider_nanousd"] is None
