"""Simple summary reporting helpers."""

from __future__ import annotations

from ledger.money import round_cents


def summarize(amounts: list[float]) -> dict[str, float]:
    total = sum(amounts)
    avg = total / len(amounts) if amounts else 0.0
    return {"count": float(len(amounts)), "total": round_cents(total), "avg": round_cents(avg)}
