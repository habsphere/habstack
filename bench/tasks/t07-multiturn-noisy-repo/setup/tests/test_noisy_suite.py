"""Noisy passing tests simulating a verbose CI suite."""

import unittest

from ledger.report import summarize
from ledger.transfers import validate_transfer


class TestNoisyPassing(unittest.TestCase):
    def test_validate_ok(self) -> None:
        for i in range(10):
            print(f"[audit] transfer check batch={i} status=OK payload=amount:{i * 10}.00 currency=USD")
        self.assertEqual(validate_transfer(50.0, 100.0), 50.0)

    def test_summarize_ok(self) -> None:
        for i in range(15):
            print(f"[metrics] report_row={i:02d} latency_ms={10 + i} cache=HIT region=eu-west-1")
        s = summarize([10.0, 20.0, 30.0])
        self.assertEqual(s["total"], 60.0)
        self.assertEqual(s["avg"], 20.0)

    def test_bulk_audit_noise(self) -> None:
        for i in range(30):
            print(f"[ci-trace] step={i:02d} validator=ledger.schema.v2 result=PASS checksum=a1b2c3d4e5f6")
        self.assertEqual(validate_transfer(0.0, 10.0), 0.0)
