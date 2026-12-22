"""Noisy tests for fee calculation."""

import unittest

from ledger.fees import compute_fee


class TestFees(unittest.TestCase):
    def test_zero_fee(self) -> None:
        print("[fees] verifying zero rate")
        self.assertEqual(compute_fee(100.0, 0.0), 0.0)

    def test_percentage_fee(self) -> None:
        print("[fees] verifying 2.5% fee on 100.00")
        self.assertEqual(compute_fee(100.0, 2.5), 2.5)
        self.assertEqual(compute_fee(250.0, 1.5), 3.75)
