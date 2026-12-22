"""Unit tests for h-test and h-digest-logs."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    path = REPO_ROOT / "utils" / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


h_test = _load_script("h-test")
h_digest = _load_script("h-digest-logs")


class TestHTest(unittest.TestCase):
    def test_unittest_green_strips_noise(self) -> None:
        raw = "......\n----------------------------------------------------------------------\nRan 6 tests in 0.012s\n\nOK\n"
        out = h_test.format_test_output(raw, 0)
        self.assertEqual(out, "GREEN (6 passed)\n")

    def test_unittest_red_keeps_only_failure(self) -> None:
        raw = (
            ".F.\n"
            "======================================================================\n"
            "FAIL: test_math (test_sample.TestSample)\n"
            "----------------------------------------------------------------------\n"
            "Traceback (most recent call last):\n"
            "  File \"test_sample.py\", line 4, in test_math\n"
            "    self.assertEqual(1, 2)\n"
            "AssertionError: 1 != 2\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 3 tests in 0.005s\n\n"
            "FAILED (failures=1)\n"
        )
        out = h_test.format_test_output(raw, 1)
        self.assertTrue(out.startswith("RED (2 passed, 1 failed)\n"))
        self.assertIn("FAIL: test_math", out)
        self.assertIn("AssertionError: 1 != 2", out)
        self.assertNotIn("Ran 3 tests", out)

    def test_pytest_green_and_red(self) -> None:
        green = "collected 4 items\n....\n4 passed in 0.12s\n"
        self.assertEqual(h_test.format_test_output(green, 0), "GREEN (exit 0)\n")

        green_banner = "===== 4 passed, 1 skipped in 0.12s =====\n"
        self.assertEqual(h_test.format_test_output(green_banner, 0), "GREEN (4 passed, 1 skipped)\n")

        red = (
            "===== FAILURES =====\n"
            "____ test_boom ____\n"
            "E   assert 1 == 2\n"
            "===== 1 failed, 3 passed in 0.20s =====\n"
        )
        out = h_test.format_test_output(red, 1)
        self.assertTrue(out.startswith("RED (3 passed, 1 failed)\n"))
        self.assertIn("____ test_boom ____", out)
        self.assertIn("assert 1 == 2", out)

    def test_cargo_green_and_red(self) -> None:
        green = "running 3 tests\ntest result: ok. 3 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out\n"
        self.assertEqual(h_test.format_test_output(green, 0), "GREEN (3 passed, 1 ignored)\n")

        red = (
            "failures:\n"
            "---- my_test stdout ----\n"
            "thread 'my_test' panicked\n"
            "test result: FAILED. 2 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out\n"
        )
        out = h_test.format_test_output(red, 101)
        self.assertTrue(out.startswith("RED (2 passed, 1 failed)\n"))
        self.assertIn("thread 'my_test' panicked", out)


class TestHDigestLogs(unittest.TestCase):
    def test_compress_sequence_collapses_adjacent(self) -> None:
        seq = ["read_file", "read_file", "read_file", "edit_file", "pytest"]
        self.assertEqual(h_digest._compress_sequence(seq), "read_file x3 -> edit_file -> pytest")

    def test_digest_transcript_extracts_intent_retries_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "abc12345-full" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            log_path = log_dir / "transcript.jsonl"
            events = [
                {"type": "USER_INPUT", "content": "<USER_REQUEST>\nFix failing auth test\n</USER_REQUEST>"},
                {"type": "TOOL_CALL", "tool_name": "read_file", "args": {"Path": "/repo/auth.py"}},
                {"type": "TOOL_CALL", "tool_name": "read_file", "args": {"Path": "/repo/auth.py"}},
                {"type": "TOOL_RESULT", "content": "Command exited with code 1\nAssertionError"},
                {"type": "PLANNER_RESPONSE", "usage": {"input_tokens": 1200, "cache_read_tokens": 4000}},
            ]
            log_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            d = h_digest.digest_transcript(log_path)
            self.assertEqual(d["id"], "abc12345")
            self.assertEqual(d["intent"], "Fix failing auth test")
            self.assertEqual(d["retries"], 1)
            self.assertEqual(d["errors"], 1)
            self.assertEqual(d["peak_ctx"], 5200)
            self.assertEqual(d["outcome"], "err:1")

            rendered = h_digest.format_digest_lines([d])
            self.assertIn("[abc12345] Fix failing auth test", rendered)
            self.assertIn("read_file:.py:auth.py x2", rendered)
            self.assertIn("retries=1 errors=1", rendered)


if __name__ == "__main__":
    unittest.main()
