"""Noisy test suite simulating verbose CI output with 2 real bugs."""

import unittest

from src.math_ops import clamp, safe_div
from src.stats import mean, median
from src.text_ops import slugify, truncate


def _make_noisy_test(idx: int):
    def _test(self) -> None:
        print(f"[noise {idx:02d}] " + ("trace=ok payload=abcdef0123456789 " * 6))
        self.assertEqual(safe_div(idx * 2, 2), idx)
        self.assertEqual(mean([idx, idx + 2]), idx + 1)
        self.assertEqual(median([idx + 1, idx, idx + 2]), idx + 1)
        self.assertEqual(truncate("hello world", 5), "hello")
    return _test


class TestNoisySuite(unittest.TestCase):
    def test_clamp_bounds(self) -> None:
        self.assertEqual(clamp(-5, 0, 10), 0)
        self.assertEqual(clamp(15, 0, 10), 10)
        self.assertEqual(clamp(4, 0, 10), 4)

    def test_slugify_normalizes(self) -> None:
        self.assertEqual(slugify("Hello, World!"), "hello-world")
        self.assertEqual(slugify("  a   b  "), "a-b")
        self.assertEqual(slugify("v1.0--beta"), "v1-0-beta")


for _i in range(1, 26):
    setattr(TestNoisySuite, f"test_noisy_check_{_i:02d}", _make_noisy_test(_i))


if __name__ == "__main__":
    unittest.main()
