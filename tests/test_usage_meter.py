"""Unit tests for telemetry.usage, hooks.agy.usage_meter, and utils/h-usage."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hooks.agy import usage_meter
from telemetry.usage import (
    compute_bucket_delta,
    format_reset_countdown,
    inspect_prompt_transcript,
    parse_agy_usage_json,
    select_bucket_pair,
)


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _sample_quota(g5: float, gw: float, g5_reset: str = "2026-12-21T23:32:51Z", p5: float = 1.0, pw: float = 1.0) -> dict:
    return {
        "gemini-5h": {"id": "gemini-5h", "group": "Gemini Models", "window": "5h", "remaining_fraction": g5, "reset_time": g5_reset},
        "gemini-weekly": {"id": "gemini-weekly", "group": "Gemini Models", "window": "weekly", "remaining_fraction": gw, "reset_time": "2026-12-28T18:32:51Z"},
        "3p-5h": {"id": "3p-5h", "group": "Claude and GPT models", "window": "5h", "remaining_fraction": p5, "reset_time": ""},
        "3p-weekly": {"id": "3p-weekly", "group": "Claude and GPT models", "window": "weekly", "remaining_fraction": pw, "reset_time": ""},
    }


class TestUsageHelpers(unittest.TestCase):
    def test_parse_agy_usage_json_with_noise(self) -> None:
        raw = 'Fetching...\n' + json.dumps(
            {
                "command": {
                    "name": "usage",
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [
                                    {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.625, "reset_time": "2026-12-21T23:32:51Z"},
                                    {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.90, "reset_time": "2026-12-28T18:32:51Z"},
                                ],
                            },
                            {
                                "name": "Claude and GPT models",
                                "buckets": [
                                    {"id": "3p-5h", "window": "5h", "remaining_fraction": 1.0},
                                    {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0},
                                ],
                            },
                        ]
                    },
                }
            }
        )
        parsed = parse_agy_usage_json(raw)
        self.assertIn("gemini-5h", parsed)
        self.assertAlmostEqual(parsed["gemini-5h"]["remaining_fraction"], 0.625)
        self.assertEqual(parsed["3p-5h"]["reset_time"], "")
        self.assertEqual(parse_agy_usage_json("not json"), {})

    def test_format_reset_countdown(self) -> None:
        base = 1797890000.0  # reference epoch
        self.assertEqual(format_reset_countdown("2020-01-01T00:00:00Z", now_ts=base), "now")
        self.assertEqual(format_reset_countdown("", now_ts=base), "")
        from datetime import datetime, timezone

        def _iso(offset_sec: int) -> str:
            return datetime.fromtimestamp(base + offset_sec, tz=timezone.utc).isoformat().replace("+00:00", "Z")

        self.assertEqual(format_reset_countdown(_iso(45 * 60), now_ts=base), "45m")
        self.assertEqual(format_reset_countdown(_iso(2 * 3600 + 15 * 60), now_ts=base), "2h15m")
        self.assertEqual(format_reset_countdown(_iso(2 * 86400 + 3 * 3600), now_ts=base), "2d3h")

    def test_inspect_prompt_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript_full.jsonl"
            _write_jsonl(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT"},
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 100, "tool_calls": []},
                    {"step_index": 2, "type": "USER_INPUT"},
                    {"step_index": 3, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 500, "cache_read_tokens": 1000, "output_tokens": 50, "tool_calls": [{"name": "run_command"}]},
                    {"step_index": 4, "type": "GENERIC"},
                    {"step_index": 5, "type": "PLANNER_RESPONSE", "model": "gemini-helium-medium", "input_tokens": 400, "cache_read_tokens": 1500, "output_tokens": 80, "tool_calls": []},
                ],
            )
            info = inspect_prompt_transcript(tp)
            self.assertEqual(info["last_user_step"], 2)
            self.assertEqual(info["latest_planner_step"], 5)
            self.assertFalse(info["latest_planner_has_tools"])
            self.assertEqual(info["prompt_calls"], 2)
            self.assertEqual(info["session_calls"], 3)
            # Step 3: 500 + 100 + 250 = 850; Step 5: 400 + 150 + 400 = 950 -> 1800
            self.assertAlmostEqual(info["prompt_ewu"], 1800.0)
            self.assertEqual(info["prompt_models"], ["gemini-4-neon-high", "gemini-helium-medium"])

    def test_select_bucket_pair_and_delta(self) -> None:
        before = _sample_quota(0.80, 0.90, p5=1.0, pw=1.0)
        after = _sample_quota(0.80, 0.90, p5=0.98, pw=0.995)
        self.assertEqual(select_bucket_pair(before, after, ["gemini-4-neon-high"]), ("3p-5h", "3p-weekly", "3p "))
        self.assertEqual(select_bucket_pair(None, None, ["claude-sonnet-5.5"]), ("3p-5h", "3p-weekly", "3p "))
        self.assertEqual(select_bucket_pair(None, None, ["gemini-4-neon-high"]), ("gemini-5h", "gemini-weekly", ""))

        d_norm = compute_bucket_delta(
            {"remaining_fraction": 0.63, "reset_time": "2026-12-21T23:32:51Z"},
            {"remaining_fraction": 0.62, "reset_time": "2026-12-21T23:32:51Z"},
        )
        self.assertAlmostEqual(d_norm["delta_pct"], 1.0)
        self.assertFalse(d_norm["window_reset"])

        d_reset = compute_bucket_delta(
            {"remaining_fraction": 0.12, "reset_time": "2026-12-21T20:00:00Z"},
            {"remaining_fraction": 0.99, "reset_time": "2026-12-22T01:00:00Z"},
        )
        self.assertTrue(d_reset["window_reset"])
        self.assertIsNone(d_reset["delta_pct"])


class TestUsageMeterHook(unittest.TestCase):
    def test_lifecycle_dedup_and_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript_full.jsonl"
            art = root / "artifacts"
            _write_jsonl(tp, [{"step_index": 10, "type": "USER_INPUT"}])

            fetches = [
                _sample_quota(0.6271, 0.9000, g5_reset="2026-12-21T23:32:51Z"),
                _sample_quota(0.6149, 0.8980, g5_reset="2026-12-21T23:32:51Z"),
            ]
            call_count = 0

            def fetcher() -> dict:
                nonlocal call_count
                val = fetches[min(call_count, len(fetches) - 1)]
                call_count += 1
                return val

            base_payload = {
                "conversationId": "conv-1",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
            }

            # PreInvocation invocationNum=0 captures baseline
            self.assertEqual(usage_meter.handle({**base_payload, "hookEventName": "PreInvocation", "invocationNum": 0}, usage_fetcher=fetcher), {})
            self.assertEqual(call_count, 1)

            # invocationNum=1 skips RPC
            self.assertEqual(usage_meter.handle({**base_payload, "hookEventName": "PreInvocation", "invocationNum": 1}, usage_fetcher=fetcher), {})
            self.assertEqual(call_count, 1)

            # Plan->execute handoff on same USER_INPUT preserves baseline
            self.assertEqual(usage_meter.handle({**base_payload, "hookEventName": "PreInvocation", "invocationNum": 0}, usage_fetcher=fetcher), {})
            self.assertEqual(call_count, 1)

            # Intermediate tool-call response skips RPC
            _write_jsonl(
                tp,
                [
                    {"step_index": 10, "type": "USER_INPUT"},
                    {"step_index": 11, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 2000, "cache_read_tokens": 10000, "output_tokens": 100, "tool_calls": [{"name": "read_file"}]},
                ],
            )
            self.assertEqual(usage_meter.handle({**base_payload, "hookEventName": "PostInvocation", "invocationNum": 0}, usage_fetcher=fetcher), {})
            self.assertEqual(call_count, 1)

            # Final no-tool response emits user_markdown with empty systemMessage
            _write_jsonl(
                tp,
                [
                    {"step_index": 10, "type": "USER_INPUT"},
                    {"step_index": 11, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 2000, "cache_read_tokens": 10000, "output_tokens": 100, "tool_calls": [{"name": "read_file"}]},
                    {"step_index": 12, "type": "GENERIC"},
                    {"step_index": 13, "type": "PLANNER_RESPONSE", "model": "gemini-helium-medium", "input_tokens": 1000, "cache_read_tokens": 12000, "output_tokens": 200, "tool_calls": []},
                ],
            )
            from datetime import datetime, timezone

            now_ts = datetime(2026, 12, 21, 22, 42, 51, tzinfo=timezone.utc).timestamp()
            out = usage_meter.handle({**base_payload, "hookEventName": "PostInvocation", "invocationNum": 1}, usage_fetcher=fetcher, now_ts=now_ts)
            self.assertEqual(call_count, 2)
            sm = out["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm["systemMessage"], "")
            md = sm["metadata"]["user_markdown"]
            self.assertIn("EWU 6.7k (2 calls, ctx 13k)", md)
            self.assertIn("5h -1.22% (61.5% left, resets 50m)", md)
            self.assertIn("wk -0.20% (89.8% left)", md)

            # Repeated PostInvocation on same step is deduplicated
            self.assertEqual(usage_meter.handle({**base_payload, "hookEventName": "PostInvocation", "invocationNum": 1}, usage_fetcher=fetcher), {})
            self.assertEqual(call_count, 2)

    def test_disabled_and_rpc_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript_full.jsonl"
            art = root / "artifacts"
            _write_jsonl(
                tp,
                [
                    {"step_index": 1, "type": "USER_INPUT"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 50, "tool_calls": []},
                ],
            )
            payload = {"conversationId": "conv-2", "transcriptPath": str(tp), "artifactDirectoryPath": str(art), "hookEventName": "PostInvocation"}
            old = os.environ.get("HABSTACK_USAGE_METER")
            try:
                os.environ["HABSTACK_USAGE_METER"] = "0"
                self.assertEqual(usage_meter.handle(payload, usage_fetcher=lambda: None), {})
            finally:
                if old is None:
                    os.environ.pop("HABSTACK_USAGE_METER", None)
                else:
                    os.environ["HABSTACK_USAGE_METER"] = old

            out = usage_meter.handle(payload, usage_fetcher=lambda: None)
            self.assertIn("5h n/a", out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_run_hook_and_cli_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript_full.jsonl"
            art = root / "artifacts"
            _write_jsonl(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT"},
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 800, "cache_read_tokens": 2000, "output_tokens": 100, "tool_calls": []},
                ],
            )
            env = {**os.environ, "HABSTACK_USAGE_SKIP_RPC": "1"}
            runner = REPO_ROOT / "hooks" / "agy" / "plugin" / "run_hook.py"

            p_pre = subprocess.run(
                [sys.executable, str(runner), "usage_meter"],
                input=json.dumps({"hookEventName": "PreInvocation", "invocationNum": 0, "conversationId": "sub", "transcriptPath": str(tp), "artifactDirectoryPath": str(art)}),
                capture_output=True,
                text=True,
                env=env,
                timeout=5,
            )
            self.assertEqual(p_pre.returncode, 0)
            self.assertEqual(json.loads(p_pre.stdout), {})

            p_post = subprocess.run(
                [sys.executable, str(runner), "usage_meter"],
                input=json.dumps({"hookEventName": "PostInvocation", "invocationNum": 0, "conversationId": "sub", "transcriptPath": str(tp), "artifactDirectoryPath": str(art)}),
                capture_output=True,
                text=True,
                env=env,
                timeout=5,
            )
            self.assertEqual(p_post.returncode, 0)
            data = json.loads(p_post.stdout)
            self.assertIn("EWU 1.5k", data["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            p_cli = subprocess.run(
                [sys.executable, str(REPO_ROOT / "utils" / "h-usage"), "--transcript", str(tp), "--ewu-only", "--json"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(p_cli.returncode, 0)
            cli_data = json.loads(p_cli.stdout)
            self.assertAlmostEqual(cli_data["prompt"]["ewu"], 1500.0)
            self.assertIn("EWU 1.5k", cli_data["summary"])


if __name__ == "__main__":
    unittest.main()
