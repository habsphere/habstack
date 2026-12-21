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

            # last_line is persisted and preserved across the next PreInvocation
            sp = art / "scratch" / ".habstack_hook_state.json"
            state = json.loads(sp.read_text(encoding="utf-8"))
            self.assertEqual(state["usage_meter"]["last_line"], md)

            _write_jsonl(
                tp,
                [
                    {"step_index": 10, "type": "USER_INPUT"},
                    {"step_index": 11, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 2000, "cache_read_tokens": 10000, "output_tokens": 100, "tool_calls": [{"name": "read_file"}]},
                    {"step_index": 12, "type": "GENERIC"},
                    {"step_index": 13, "type": "PLANNER_RESPONSE", "model": "gemini-helium-medium", "input_tokens": 1000, "cache_read_tokens": 12000, "output_tokens": 200, "tool_calls": []},
                    {"step_index": 14, "type": "USER_INPUT"},
                ],
            )
            self.assertEqual(usage_meter.handle({**base_payload, "hookEventName": "PreInvocation", "invocationNum": 0}, usage_fetcher=fetcher), {})
            state_after_pre = json.loads(sp.read_text(encoding="utf-8"))
            self.assertEqual(state_after_pre["usage_meter"]["start_step"], 14)
            self.assertIsNone(state_after_pre["usage_meter"]["reported_step"])
            self.assertEqual(state_after_pre["usage_meter"]["last_line"], md)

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

    def test_statusline_rendering_and_cli_subprocess(self) -> None:
        import importlib.machinery
        import importlib.util
        from datetime import datetime, timezone

        sl_path = REPO_ROOT / "utils" / "h-statusline"
        loader = importlib.machinery.SourceFileLoader("h_statusline_mod", str(sl_path))
        spec = importlib.util.spec_from_loader("h_statusline_mod", loader)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            agy_dir = Path(tmp) / "agy"
            conv_dir = agy_dir / "brain" / "conv-sl"
            tp = conv_dir / ".system_generated" / "logs" / "transcript_full.jsonl"
            sp = conv_dir / "scratch" / ".habstack_hook_state.json"
            _write_jsonl(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT"},
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 1000, "cache_read_tokens": 4000, "output_tokens": 100, "tool_calls": []},
                ],
            )
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(
                json.dumps(
                    {
                        "usage_meter": {
                            "start_step": 0,
                            "before_quota": _sample_quota(0.60, 0.90),
                            "last_line": "usage: EWU 1.9k (1 call, ctx 5k) | 5h -0.50% (59.5% left, resets 40m) | wk -0.10% (89.9% left)",
                        }
                    }
                ),
                encoding="utf-8",
            )

            # 1) Renders from last_line with model display_name
            line = mod.format_statusline(
                {
                    "conversation_id": "conv-sl",
                    "transcript_path": str(tp),
                    "model": {"display_name": "Gemini 4 Neon", "effort": "high"},
                },
                agy_dir=agy_dir,
            )
            self.assertEqual(
                line,
                "Gemini 4 Neon (high) | EWU 1.9k (1 call, ctx 5k) | 5h -0.50% (59.5% left, resets 40m) | wk -0.10% (89.9% left)",
            )

            # 2) Fallback when last_line is absent but before_quota is present
            sp.write_text(
                json.dumps({"usage_meter": {"start_step": 0, "before_quota": _sample_quota(0.60, 0.90, g5_reset="2026-12-21T23:32:51Z")}}),
                encoding="utf-8",
            )
            now_ts = datetime(2026, 12, 21, 22, 42, 51, tzinfo=timezone.utc).timestamp()
            line_q = mod.format_statusline(
                {"conversation_id": "conv-sl", "transcript_path": str(tp)},
                agy_dir=agy_dir,
                now_ts=now_ts,
            )
            self.assertIn("EWU 1.9k (1 call, ctx 5k)", line_q)
            self.assertIn("5h 60.0% left (resets 50m)", line_q)
            self.assertIn("wk 90.0% left", line_q)

            # 3) Fallback when no hook state exists: transcript EWU only
            sp.unlink()
            line_ewu = mod.format_statusline({"transcript_path": str(tp)}, agy_dir=agy_dir)
            self.assertEqual(line_ewu, "EWU 1.9k (1 call, ctx 5k)")

            # 4) Fallback when no transcript and no hook state: context_window.used_percentage
            line_ctx = mod.format_statusline(
                {"conversation_id": "missing", "context_window": {"used_percentage": 42.3}},
                agy_dir=agy_dir,
            )
            self.assertEqual(line_ctx, "ctx 42%")

            # 5) Subprocess execution with valid and malformed JSON on stdin
            p_ok = subprocess.run(
                [sys.executable, str(sl_path), "--agy-dir", str(agy_dir)],
                input=json.dumps({"conversation_id": "conv-sl", "transcript_path": str(tp)}),
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(p_ok.returncode, 0)
            self.assertEqual(p_ok.stdout.strip(), "EWU 1.9k (1 call, ctx 5k)")

            p_bad = subprocess.run(
                [sys.executable, str(sl_path), "--agy-dir", str(agy_dir)],
                input="{not-json",
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(p_bad.returncode, 0)

    def test_pending_quota_and_async_settlement(self) -> None:
        import importlib.machinery
        import importlib.util
        from datetime import datetime, timezone

        from hooks.agy.common import save_state
        from telemetry.usage import compute_bucket_delta, format_usage_line, is_quota_pending

        sl_path = REPO_ROOT / "utils" / "h-statusline"
        loader = importlib.machinery.SourceFileLoader("h_statusline_mod2", str(sl_path))
        spec = importlib.util.spec_from_loader("h_statusline_mod2", loader)
        assert spec is not None and spec.loader is not None
        sl_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sl_mod)

        # 1) is_quota_pending matrix
        q_same = _sample_quota(0.5408, 0.8802, g5_reset="2026-12-21T23:32:51Z")
        q_drop_5h = _sample_quota(0.5308, 0.8802, g5_reset="2026-12-21T23:32:51Z")
        q_reset = _sample_quota(0.9900, 0.8802, g5_reset="2026-12-22T04:32:51Z")
        info_nz = {"prompt_calls": 2, "prompt_ewu": 25000.0, "last_context_tokens": 50000, "prompt_models": ["gemini-4-neon-high"]}
        info_zero = {"prompt_calls": 0, "prompt_ewu": 0.0, "last_context_tokens": 0, "prompt_models": []}

        d5_0 = compute_bucket_delta(q_same["gemini-5h"], q_same["gemini-5h"])
        dw_0 = compute_bucket_delta(q_same["gemini-weekly"], q_same["gemini-weekly"])
        d5_drop = compute_bucket_delta(q_same["gemini-5h"], q_drop_5h["gemini-5h"])
        d5_rst = compute_bucket_delta(q_same["gemini-5h"], q_reset["gemini-5h"])

        self.assertTrue(is_quota_pending(info_nz, d5_0, dw_0))
        self.assertTrue(is_quota_pending(info_nz, d5_0, None))
        self.assertFalse(is_quota_pending(info_nz, d5_drop, dw_0))
        self.assertFalse(is_quota_pending(info_nz, d5_rst, dw_0))
        self.assertFalse(is_quota_pending(info_zero, d5_0, dw_0))

        # 2) format_usage_line(..., pending=True) renders "pending" instead of "0.00%"
        now_ts = datetime(2026, 12, 21, 23, 29, 51, tzinfo=timezone.utc).timestamp()
        pending_line = format_usage_line(info_nz, d5_0, dw_0, now_ts=now_ts, pending=True)
        self.assertIn("5h pending (54.1% left, resets 3m)", pending_line)
        self.assertIn("wk pending (88.0% left)", pending_line)
        self.assertNotIn("0.00%", pending_line)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript_full.jsonl"
            art = root / "artifacts"
            sp = art / "scratch" / ".habstack_hook_state.json"
            _write_jsonl(tp, [{"step_index": 10, "type": "USER_INPUT"}])
            base_payload = {
                "conversationId": "conv-settle",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
            }

            # 3) Fast prompt (before == after) emits pending and stores structured state
            usage_meter.handle(
                {**base_payload, "hookEventName": "PreInvocation", "invocationNum": 0},
                usage_fetcher=lambda: q_same,
                now_ts=now_ts,
            )
            _write_jsonl(
                tp,
                [
                    {"step_index": 10, "type": "USER_INPUT"},
                    {"step_index": 11, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 2000, "cache_read_tokens": 10000, "output_tokens": 200, "tool_calls": []},
                ],
            )
            out = usage_meter.handle(
                {**base_payload, "hookEventName": "PostInvocation", "invocationNum": 0},
                usage_fetcher=lambda: q_same,
                now_ts=now_ts,
            )
            md = out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
            self.assertIn("5h pending", md)
            self.assertIn("wk pending", md)

            state = json.loads(sp.read_text(encoding="utf-8"))
            um = state["usage_meter"]
            self.assertFalse(um["last_settled"])
            self.assertEqual(um["last_reported_step"], 11)
            self.assertEqual(um["last_after_quota"]["gemini-5h"]["remaining_fraction"], 0.5408)

            # Statusline renders live pending countdown from structured state
            sl_pending = sl_mod.format_statusline(
                {"conversation_id": "conv-settle", "transcript_path": str(tp)},
                state_file=sp,
                now_ts=now_ts + 60,
            )
            self.assertIn("5h pending (54.1% left, resets 2m)", sl_pending)

            # 4) settle_state_file updates state when delayed drop arrives
            poll_seq = iter([q_same, q_drop_5h])
            settled = usage_meter.settle_state_file(
                sp,
                target_step=11,
                delays=(0.0, 0.0, 0.0),
                usage_fetcher=lambda: next(poll_seq),
                sleep_fn=lambda _: None,
                now_ts=now_ts + 60,
            )
            self.assertTrue(settled)
            state2 = json.loads(sp.read_text(encoding="utf-8"))
            self.assertTrue(state2["usage_meter"]["last_settled"])
            self.assertIn("5h -1.00% (53.1% left", state2["usage_meter"]["last_line"])

            sl_settled = sl_mod.format_statusline(
                {"conversation_id": "conv-settle", "transcript_path": str(tp)},
                state_file=sp,
                now_ts=now_ts + 60,
            )
            self.assertIn("5h -1.00% (53.1% left, resets 2m)", sl_settled)

            # 5) settle_state_file aborts if last_reported_step moved on
            um_stale = state2["usage_meter"]
            um_stale["last_settled"] = False
            um_stale["last_reported_step"] = 20
            save_state(sp, state2)
            aborted = usage_meter.settle_state_file(
                sp,
                target_step=11,
                delays=(0.0,),
                usage_fetcher=lambda: q_drop_5h,
                sleep_fn=lambda _: None,
            )
            self.assertFalse(aborted)
            self.assertFalse(json.loads(sp.read_text(encoding="utf-8"))["usage_meter"]["last_settled"])

            # 6) Exhausted retries flip pending -> 0.00% (last_settled=True)
            um_stale["last_reported_step"] = 11
            um_stale["last_after_quota"] = q_same
            um_stale["last_before_quota"] = q_same
            save_state(sp, state2)
            exhausted = usage_meter.settle_state_file(
                sp,
                target_step=11,
                delays=(0.0, 0.0),
                usage_fetcher=lambda: q_same,
                sleep_fn=lambda _: None,
                now_ts=now_ts,
            )
            self.assertFalse(exhausted)
            state_ex = json.loads(sp.read_text(encoding="utf-8"))
            self.assertTrue(state_ex["usage_meter"]["last_settled"])
            self.assertIn("5h 0.00%", state_ex["usage_meter"]["last_line"])

            # 7) PreInvocation opportunistic settlement settles previous prompt with 0 extra RPCs
            um_opp = state_ex["usage_meter"]
            um_opp["last_settled"] = False
            um_opp["last_before_quota"] = q_same
            um_opp["last_after_quota"] = q_same
            um_opp["reported_step"] = 11
            save_state(sp, state_ex)
            _write_jsonl(
                tp,
                [
                    {"step_index": 10, "type": "USER_INPUT"},
                    {"step_index": 11, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 2000, "cache_read_tokens": 10000, "output_tokens": 200, "tool_calls": []},
                    {"step_index": 12, "type": "USER_INPUT"},
                ],
            )
            pre_calls = 0

            def pre_fetch() -> dict:
                nonlocal pre_calls
                pre_calls += 1
                return q_drop_5h

            usage_meter.handle(
                {**base_payload, "hookEventName": "PreInvocation", "invocationNum": 0},
                usage_fetcher=pre_fetch,
                now_ts=now_ts,
            )
            self.assertEqual(pre_calls, 1)
            state_opp = json.loads(sp.read_text(encoding="utf-8"))
            self.assertTrue(state_opp["usage_meter"]["last_settled"])
            self.assertIn("5h -1.00% (53.1% left", state_opp["usage_meter"]["last_line"])

            # 8) Atomic save_state leaves no stray .tmp files
            tmp_files = list(sp.parent.glob("*.tmp"))
            self.assertEqual(tmp_files, [])


if __name__ == "__main__":
    unittest.main()
