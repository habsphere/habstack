"""Fee calculation logic."""

from __future__ import annotations

from ledger.money import round_cents


def compute_fee(amount: float, rate_pct: float) -> float:
    # BUG: forgets to divide rate_pct by 100.0
    raw = float(amount) * float(rate_pct)
    return round_cents(raw)
