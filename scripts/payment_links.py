"""Match payment access logs to authorization spans and check competing signals."""

from typing import Any

Row = dict[str, Any]
ROUTE = "/v1/authorizations"


def linked(rows: list[Row], metrics: list[Row], logs: list[Row], end: int) -> bool:
    if len(rows) != 6 or len(logs) != 6 or len({r["trace_id"] for r in rows}) != 6:
        return False
    status = str(rows[0]["http"]["payment"])
    if metrics != [dict(route=ROUTE, status=status, evaluated_ns=end)]:
        return False
    events = {e["trace_id"]: e for e in logs}
    for t in rows:
        e = events.get(t["trace_id"])
        if (
            not e
            or e["span_id"] != t["payment_span"]
            or e["route"] != ROUTE
            or e["status"] != status
            or str(t["http"]["payment"]) != status
        ):
            return False
        start, finish = t["payment_start"], t["payment_end"]
        duration = e["duration_ms"] * 1_000_000
        # Middleware starts its monotonic timer before entering the payment span.
        # The enclosing order starts before either timer, including on late replies.
        if not (
            t["order_start"] <= start <= e["event_ns"] <= finish
            and 0 < duration <= e["event_ns"] - t["order_start"]
        ):
            return False
        if t["transport"] and (
            e["event_ns"] <= t["client_end"] or duration <= t["client_end"] - start
        ):
            return False
    return True


def clean_memory_path(rows: list[Row], metrics: list[Row], logs: list[Row], end: int) -> bool:
    return all(
        t["http"] == dict(gateway=200, order=200, inventory=200, payment=200)
        and bool(t["memory"])
        and t["transport"] is False
        and t["order_start"]
        <= t["inventory_end"]
        <= t["payment_start"]
        <= t["payment_end"]
        <= t["client_end"]
        <= t["order_end"]
        for t in rows
    ) and linked(rows, metrics, logs, end)
