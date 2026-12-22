"""Transfer validation helpers."""

from __future__ import annotations

from ledger.money import round_cents


def validate_transfer(amount: float, max_limit: float = 1000.0) -> float:
    if amount < 0 or amount > max_limit:
        raise ValueError(f"amount {amount} out of bounds [0, {max_limit}]")
    return round_cents(amount)
