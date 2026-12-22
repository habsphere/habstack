"""Noisy tests for currency rounding."""

import unittest

from ledger.money import round_cents


class TestMoney(unittest.TestCase):
    def test_round_simple(self) -> None:
        print("[money] checking simple rounding cases")
        self.assertEqual(round_cents(1.234), 1.23)
        self.assertEqual(round_cents(1.236), 1.24)

    def test_round_half_up(self) -> None:
        print("[money] checking ROUND_HALF_UP boundary values")
        self.assertEqual(round_cents(1.005), 1.01)
        self.assertEqual(round_cents(2.345), 2.35)
        self.assertEqual(round_cents(0.145), 0.15)
