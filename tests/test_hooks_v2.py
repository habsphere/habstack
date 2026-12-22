"""Unit tests for cmd_rewrite, conditional session_brief, and hook telemetry logging."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from datetime import datetime, timedelta, timezone
from hooks.agy import cache_guard, cmd_rewrite, common, drift_guard, session_brief


class TestCmdRewrite(unittest.TestCase):
    def test_rewrites_test_and_diff_commands(self) -> None:
        r1 = cmd_rewrite.rewrite_command("pytest -q")
        self.assertIsNotNone(r1)
        assert r1 is not None
        self.assertIn("h-test -- pytest -q", r1)

        r2 = cmd_rewrite.rewrite_command("python3 -m unittest discover -s tests -v")
        self.assertIsNotNone(r2)
        assert r2 is not None
        self.assertIn("h-test -- python3 -m unittest discover -s tests -v", r2)

        r3 = cmd_rewrite.rewrite_command("git diff HEAD~1")
        self.assertIsNotNone(r3)
        assert r3 is not None
        self.assertIn("h-diff HEAD~1", r3)

        r4 = cmd_rewrite.rewrite_command("python3 -m unittest discover -s tests -v 2>&1")
        self.assertIsNotNone(r4)
        assert r4 is not None
        self.assertIn("h-test -- python3 -m unittest discover -s tests -v", r4)
        self.assertNotIn("2>&1", r4)

        self.assertEqual(cmd_rewrite.rewrite_command("git status"), "git status -s")
        self.assertIsNone(cmd_rewrite.rewrite_command("git status -s"))
        self.assertIsNone(cmd_rewrite.rewrite_command("git status --short"))

        self.assertEqual(cmd_rewrite.rewrite_command("git log"), "git log -n 10 --oneline")
        self.assertIsNone(cmd_rewrite.rewrite_command("git log -n 5"))
        self.assertIsNone(cmd_rewrite.rewrite_command("git log --oneline"))

    def test_rewrites_safe_and_chain_commands(self) -> None:
        r_chain = cmd_rewrite.rewrite_command("cd pkg && pytest -q")
        self.assertIsNotNone(r_chain)
        assert r_chain is not None
        self.assertIn("cd pkg && ", r_chain)
        self.assertIn("h-test -- pytest -q", r_chain)

    def test_skips_unsafe_already_wrapped_and_stat(self) -> None:
        self.assertIsNone(cmd_rewrite.rewrite_command("pytest || echo fail"))
        self.assertIsNone(cmd_rewrite.rewrite_command("pytest; echo done"))
        self.assertIsNone(cmd_rewrite.rewrite_command("git diff | head -n 20"))
        self.assertIsNone(cmd_rewrite.rewrite_command("git diff --stat"))
        self.assertIsNone(cmd_rewrite.rewrite_command("./utils/h-test -- pytest"))
        self.assertIsNone(cmd_rewrite.rewrite_command("ls -la"))

    def test_handle_returns_overwrite(self) -> None:
        out = cmd_rewrite.handle({"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest"}}})
        self.assertEqual(out["decision"], "allow")
        self.assertIn("overwrite", out)
        self.assertIn("h-test -- pytest", out["overwrite"]["CommandLine"])


class TestConditionalSessionBrief(unittest.TestCase):
    def _init_repo(self, root: Path, n_files: int) -> None:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@local",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@local",
        }
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
        for i in range(n_files):
            (root / f"f{i}.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=root, check=True, env=env)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True, env=env)

    def test_skips_tiny_clean_repo_and_injects_on_larger_or_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            small = Path(tmp) / "small"
            small.mkdir()
            self._init_repo(small, 2)
            self.assertTrue(session_brief._should_skip_brief(str(small)))

            # Untracked .agents/ plugin dir should not mark repo dirty
            plug = small / ".agents" / "plugins" / "habstack"
            plug.mkdir(parents=True)
            (plug / "plugin.json").write_text('{"name":"habstack"}\n', encoding="utf-8")
            self.assertTrue(session_brief._should_skip_brief(str(small)))

            # Dirty file triggers brief
            (small / "f0.py").write_text("x = 2\n", encoding="utf-8")
            self.assertFalse(session_brief._should_skip_brief(str(small)))

            large = Path(tmp) / "large"
            large.mkdir()
            self._init_repo(large, 10)
            self.assertFalse(session_brief._should_skip_brief(str(large)))


class TestHookLog(unittest.TestCase):
    def test_log_hook_event_writes_ndjson(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "hooks.jsonl"
            with patch.dict(os.environ, {"HABSTACK_HOOK_LOG": str(log_file)}):
                common.log_hook_event("cmd_rewrite", {"decision": "allow", "overwrite": {"CommandLine": "x"}})
            recs = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["hook"], "cmd_rewrite")
            self.assertTrue(recs[0]["rewritten"])


class TestCacheGuardAutoWakeup(unittest.TestCase):
    def _write_jsonl(self, path: Path, records: list[dict]) -> None:
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    def test_skips_cold_block_on_timer_or_tool_wakeup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript_full.jsonl"
            old_ts = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
            base_payload = {
                "conversationId": "c-wake",
                "invocationNum": 0,
                "transcriptPath": str(tp),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "run benchmarks",
                "cwd": tmp,
            }

            # 1. SYSTEM_MESSAGE after old PLANNER_RESPONSE (timer/background task wakeup) -> allow
            self._write_jsonl(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "run benchmarks"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 55000,
                        "cache_read_tokens": 0,
                        "created_at": old_ts,
                    },
                    {"step_index": 2, "type": "SYSTEM_MESSAGE", "content": "timer fired"},
                ],
            )
            self.assertEqual(cache_guard.handle(base_payload), {})

            # 2. GENERIC tool result after old PLANNER_RESPONSE -> allow
            self._write_jsonl(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "run benchmarks"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 55000,
                        "cache_read_tokens": 0,
                        "created_at": old_ts,
                    },
                    {"step_index": 2, "type": "GENERIC", "content": "Command exited with code 0"},
                ],
            )
            self.assertEqual(cache_guard.handle(base_payload), {})

            # 3. Model switch still terminates even on SYSTEM_MESSAGE wakeup
            sw_payload = dict(base_payload, modelName="gemini-4-hydrogen-medium")
            out_sw = cache_guard.handle(sw_payload)
            self.assertEqual(out_sw.get("terminationBehavior"), "terminate")
            self.assertIn("model switch", out_sw["injectSteps"][0]["errorMessage"]["userMessage"])

            # 4. New USER_INPUT after SYSTEM_MESSAGE -> cold cache block still triggers
            self._write_jsonl(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "run benchmarks"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 55000,
                        "cache_read_tokens": 0,
                        "created_at": old_ts,
                    },
                    {"step_index": 2, "type": "SYSTEM_MESSAGE", "content": "timer fired"},
                    {"step_index": 3, "type": "USER_INPUT", "content": "next task"},
                ],
            )
            out_cold = cache_guard.handle(base_payload)
            self.assertEqual(out_cold.get("terminationBehavior"), "terminate")
            self.assertIn("cache cold", out_cold["injectSteps"][0]["errorMessage"]["userMessage"])


class TestDragGatedDriftGuard(unittest.TestCase):
    def _write_jsonl(self, path: Path, records: list[dict]) -> None:
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    def test_allows_high_ctx_short_burst_and_triggers_on_drag_ewu_or_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript_full.jsonl"
            art = Path(tmp) / "art"
            proj = Path(tmp) / "proj"
            proj.mkdir()
            payload = {
                "conversationId": "c-drag",
                "invocationNum": 0,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
                "cwd": str(proj),
            }

            # 1. Huge 250k context over 10 turns (225k drag EWU) -> untouched
            self._write_jsonl(
                tp,
                [{"step_index": 0, "type": "USER_INPUT", "content": "audit repo"}]
                + [
                    {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": 250000}
                    for i in range(1, 11)
                ],
            )
            self.assertEqual(drift_guard.handle(payload), {})

            # 2. Cumulative drag >= 1.5M EWU (30 turns * 500k cache_read * 0.1 = 1.5M) -> silent snapshot, 0 LLM tokens
            self._write_jsonl(
                tp,
                [{"step_index": 0, "type": "USER_INPUT", "content": "audit repo"}]
                + [
                    {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": 500000}
                    for i in range(1, 31)
                ],
            )
            out = drift_guard.handle(payload)
            self.assertEqual(out["injectSteps"][0]["systemMessage"]["systemMessage"], "")
            self.assertIn("drag 1.5M EWU", out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])
            self.assertIn("handoff saved", out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])
            self.assertTrue((proj / ".habstack" / "handoff.md").is_file())
            self.assertEqual(drift_guard.handle(payload), {})

            # 3. Compaction drop (>30%) resets epoch_turns and epoch_cache_read_ewu
            self._write_jsonl(
                tp,
                [
                    {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": 500000}
                    for i in range(1, 31)
                ]
                + [
                    {"step_index": 31, "type": "PLANNER_RESPONSE", "input_tokens": 20000, "cache_read_tokens": 100000},
                ],
            )
            info = common.inspect_transcript(tp)
            self.assertEqual(info["epoch_turns"], 1)
            self.assertEqual(info["epoch_cache_read_ewu"], 10000.0)
            self.assertEqual(drift_guard.handle(payload), {})


if __name__ == "__main__":
    unittest.main()
