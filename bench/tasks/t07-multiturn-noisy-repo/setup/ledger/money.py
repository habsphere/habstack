"""Currency rounding helpers."""

from __future__ import annotations


def round_cents(value: float) -> float:
    # BUG: uses banker's rounding (round half to even) instead of ROUND_HALF_UP
    return round(float(value), 2)
