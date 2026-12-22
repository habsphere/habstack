"""Unit tests for Claude Code and mcode parsers, hook adapters, and bench drivers."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from bench import run_ab
from hooks.claude import pre_tool_use as claude_hook
from hooks.mcode import pre_tool_use as mcode_hook
from telemetry.parsers import claude_log, mcode_log


class TestMultiHarness(unittest.TestCase):
    def test_claude_log_parser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "sess.jsonl"
            records = [
                {
                    "type": "assistant",
                    "sessionId": "cl-123",
                    "cwd": "/repo",
                    "timestamp": "2026-12-22T20:00:00Z",
                    "message": {
                        "model": "claude-sonnet",
                        "usage": {
                            "input_tokens": 1000,
                            "cache_creation_input_tokens": 200,
                            "cache_read_input_tokens": 500,
                            "output_tokens": 100,
                            "output_tokens_details": {"reasoning_tokens": 50},
                        },
                        "content": [
                            {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "pytest -q"}},
                        ],
                    },
                },
                {
                    "type": "user",
                    "sessionId": "cl-123",
                    "message": {
                        "content": [
                            {"type": "tool_result", "tool_use_id": "tu1", "content": "passed 5 tests"},
                        ],
                    },
                },
            ]
            log.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
            parsed = claude_log.parse_session_file(log)
            self.assertEqual(parsed["harness"], "claude")
            self.assertEqual(parsed["session_id"], "cl-123")
            self.assertEqual(parsed["model"], "claude-sonnet")
            self.assertEqual(len(parsed["turns"]), 1)
            self.assertEqual(len(parsed["tool_calls"]), 1)
            self.assertEqual(parsed["tool_calls"][0]["output_chars"], len("passed 5 tests"))
            self.assertGreater(parsed["totals"]["ewu"], 1500.0)

    def test_mcode_log_parser_usage_and_observability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            obs = Path(tmp) / "obs.jsonl"
            obs.write_text(json.dumps({"type": "startup", "outcome": "ok"}) + "\n", encoding="utf-8")
            p_obs = mcode_log.parse_session_file(obs)
            self.assertEqual(p_obs["events_count"], 1)
            self.assertEqual(p_obs["turns"], [])
            self.assertEqual(p_obs["totals"]["ewu"], 0.0)

            sess = Path(tmp) / "sess.jsonl"
            sess.write_text(
                json.dumps({
                    "session_id": "mc-1",
                    "model": "MiniMax-M3.1",
                    "usage": {"input_tokens": 800, "cache_read_tokens": 200, "output_tokens": 50},
                    "tool_call": {"name": "bash", "args": {"command": "pytest -q"}},
                }) + "\n",
                encoding="utf-8",
            )
            p_sess = mcode_log.parse_session_file(sess)
            self.assertEqual(p_sess["session_id"], "mc-1")
            self.assertEqual(len(p_sess["turns"]), 1)
            self.assertEqual(len(p_sess["tool_calls"]), 1)
            self.assertGreater(p_sess["totals"]["ewu"], 1000.0)

    def test_claude_and_mcode_hook_adapters(self) -> None:
        out_c = claude_hook.handle({"tool_name": "Bash", "tool_input": {"command": "git status"}})
        self.assertEqual(out_c["hookSpecificOutput"]["updatedInput"]["command"], "git status -s")
        self.assertEqual(claude_hook.handle({"tool_name": "Read", "tool_input": {"file_path": "a.py"}}), {})

        out_m = mcode_hook.handle({"tool_name": "bash", "tool_input": {"command": "git log"}})
        self.assertEqual(out_m["decision"], "allow")
        self.assertEqual(out_m["overwrite"]["command"], "git log -n 10 --oneline")

        out_m2 = mcode_hook.handle({"toolCall": {"name": "run_command", "args": {"CommandLine": "ls -la"}}})
        self.assertEqual(out_m2, {"decision": "allow"})

    def test_bench_registers_claude_and_mcode_drivers(self) -> None:
        self.assertIn("claude", run_ab.DRIVERS)
        self.assertIn("mcode", run_ab.DRIVERS)


if __name__ == "__main__":
    unittest.main()
