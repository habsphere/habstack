"""Unit tests for habstack Slice 1 telemetry, attribution, parser, and CLI tools."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from telemetry.attribution import (
    annotate_turns,
    attribute_tool_calls,
    compute_projected_tool_ewu,
    estimate_remaining_turns,
)
from telemetry.context_bill import collect_bill
from telemetry.parsers.agy_log import ingest, parse_transcript_file, strip_wrapper_headers
from telemetry.schema import WeightProfile, compute_ewu, init_db


class TestTelemetry(unittest.TestCase):
    def test_compute_ewu_default_and_custom(self) -> None:
        ewu = compute_ewu(
            uncached_input=1000,
            cache_write_input=400,
            cache_read_input=2000,
            visible_output=100,
            thinking_output=50,
        )
        # 1000 + 1.25*400 + 0.1*2000 + 5.0*(100+50) = 1000 + 500 + 200 + 750 = 2450
        self.assertAlmostEqual(ewu, 2450.0)

        custom = WeightProfile(cache_write=2.0, cache_read=0.05, output=4.0, initial_input=1.5)
        ewu2 = compute_ewu(100, 100, 200, 10, 10, weights=custom)
        # 100 + 200 + 10 + 80 = 390
        self.assertAlmostEqual(ewu2, 390.0)

    def test_compaction_eviction_and_exact_realized_ewu(self) -> None:
        turns = [
            {"turn_index": 1, "turn_type": "planner", "context_tokens": 5000, "cache_read_input": 0, "uncached_input": 5000},
            {"turn_index": 2, "turn_type": "planner", "context_tokens": 6000, "cache_read_input": 5000, "uncached_input": 1000},
            {"turn_index": 3, "turn_type": "planner", "context_tokens": 7000, "cache_read_input": 6000, "uncached_input": 1000},
            {"turn_index": 4, "turn_type": "planner", "context_tokens": 8000, "cache_read_input": 7000, "uncached_input": 1000},
            {"turn_index": 5, "turn_type": "checkpoint", "context_tokens": 9000, "cache_read_input": 8000, "uncached_input": 1000},
            {"turn_index": 6, "turn_type": "planner", "context_tokens": 2000, "cache_read_input": 0, "uncached_input": 2000},
            {"turn_index": 10, "turn_type": "planner", "context_tokens": 4000, "cache_read_input": 2000, "uncached_input": 2000},
        ]
        annotate_turns(turns)
        self.assertEqual(turns[4]["compaction_event"], 1)
        self.assertEqual(turns[5]["cache_miss_reset"], 0)  # immediately follows checkpoint

        tcs = [{"turn_index": 1, "est_tokens": 1000}]
        attribute_tool_calls(turns, tcs, weights=WeightProfile(cache_read=0.1, initial_input=1.0))
        self.assertEqual(tcs[0]["eviction_turn"], 5)
        self.assertEqual(tcs[0]["lifetime_turns"], 4)
        self.assertEqual(tcs[0]["cache_miss_recharges"], 0)
        # initial at turn 2 (1.0) + 3 cached re-reads at turns 3, 4, 5 (0.3) = 1300
        self.assertAlmostEqual(tcs[0]["realized_ewu"], 1300.0)

    def test_cache_miss_recharge_penalty(self) -> None:
        turns = [
            {"turn_index": 1, "turn_type": "planner", "context_tokens": 6000, "cache_read_input": 0, "uncached_input": 6000},
            {"turn_index": 2, "turn_type": "planner", "context_tokens": 7000, "cache_read_input": 6000, "uncached_input": 1000},
            {"turn_index": 3, "turn_type": "planner", "context_tokens": 8000, "cache_read_input": 0, "uncached_input": 8000},  # cache miss!
            {"turn_index": 4, "turn_type": "planner", "context_tokens": 9000, "cache_read_input": 8000, "uncached_input": 1000},
        ]
        annotate_turns(turns)
        self.assertEqual(turns[2]["cache_miss_reset"], 1)

        tcs = [{"turn_index": 1, "est_tokens": 100}]
        attribute_tool_calls(turns, tcs, weights=WeightProfile(cache_read=0.1, initial_input=1.0))
        # initial at turn 2 (1.0) + cache miss recharge at turn 3 (1.0) + cached read at turn 4 (0.1) = 210
        self.assertEqual(tcs[0]["cache_miss_recharges"], 1)
        self.assertAlmostEqual(tcs[0]["realized_ewu"], 210.0)

    def test_tool_call_on_final_turn_is_zero_ewu(self) -> None:
        turns = [
            {"turn_index": 1, "turn_type": "planner", "context_tokens": 1000, "cache_read_input": 0, "uncached_input": 1000},
            {"turn_index": 2, "turn_type": "planner", "context_tokens": 1500, "cache_read_input": 1000, "uncached_input": 500},
        ]
        annotate_turns(turns)
        tcs = [{"turn_index": 2, "est_tokens": 500}]
        attribute_tool_calls(turns, tcs)
        self.assertEqual(tcs[0]["eviction_turn"], 2)
        self.assertEqual(tcs[0]["lifetime_turns"], 0)
        self.assertAlmostEqual(tcs[0]["realized_ewu"], 0.0)

    def test_ongoing_remaining_turns_prior_and_projection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.sqlite"
            conn = init_db(db)
            # Empty DB -> fallback horizon
            rem, src = estimate_remaining_turns(conn, current_turn=5, default_horizon=10)
            self.assertEqual(rem, 10.0)
            self.assertIn("default_horizon", src)

            # Seed completed sessions (turn_count 10, 14, 20 -> remaining from turn 5: 5, 9, 15 -> median 9)
            for sid, tc in [("a", 10), ("b", 14), ("c", 20)]:
                conn.execute(
                    "INSERT INTO sessions (session_id, harness, is_ongoing, turn_count) VALUES (?, 'agy', 0, ?)",
                    (sid, tc),
                )
            conn.commit()
            rem2, src2 = estimate_remaining_turns(conn, current_turn=5)
            self.assertEqual(rem2, 9.0)
            self.assertIn("median_remaining", src2)

            proj = compute_projected_tool_ewu(1000, 1200.0, rem2, WeightProfile(cache_read=0.1))
            self.assertAlmostEqual(proj, 2100.0)
            conn.close()

    def test_agy_parser_and_idempotent_ingest(self) -> None:
        self.assertEqual(
            strip_wrapper_headers("Created At: 2026-12-01\nCompleted At: 2026-12-01\nhello\nworld"),
            "hello\nworld",
        )
        with tempfile.TemporaryDirectory() as tmp:
            agy_dir = Path(tmp) / "agy"
            logs_dir = agy_dir / "brain" / "sess-001" / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            db = Path(tmp) / "ledger.sqlite"

            records = [
                {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-01T10:00:00Z", "content": "hi"},
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-01T10:00:01Z",
                    "model": "gemini-4-neon-high",
                    "input_tokens": 1000,
                    "cache_read_tokens": 0,
                    "output_tokens": 50,
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
                        {"name": "read_file", "args": {"Path": "/tmp/a.py"}},
                    ],
                },
                {
                    "step_index": 2,
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-12-01T10:00:02Z",
                    "content": "Created At: x\nCompleted At: y\n" + ("a" * 400),
                },
                # Intentionally omit second GENERIC to test mismatch safety
                {
                    "step_index": 3,
                    "type": "CHECKPOINT",
                    "created_at": "2026-12-01T10:00:03Z",
                    "input_tokens": 500,
                    "cache_read_tokens": 1000,
                    "output_tokens": 100,
                },
                {
                    "step_index": 4,
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-01T10:00:04Z",
                    "model": "gemini-4-neon-high",
                    "input_tokens": 400,
                    "cache_read_tokens": 0,
                    "output_tokens": 20,
                },
            ]
            t_path = logs_dir / "transcript_full.jsonl"
            t_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            parsed = parse_transcript_file("sess-001", t_path)
            self.assertEqual(parsed["session"]["turn_count"], 3)
            self.assertEqual(parsed["session"]["compaction_count"], 1)
            self.assertEqual(len(parsed["tool_calls"]), 2)
            self.assertEqual(parsed["tool_calls"][0]["tool_bytes"], 400)
            self.assertEqual(parsed["tool_calls"][0]["command_summary"], "pytest")
            self.assertEqual(parsed["tool_calls"][1]["tool_bytes"], 0)

            s1 = ingest(agy_dir=agy_dir, db_path=db)
            self.assertEqual(s1["ingested"], 1)
            s2 = ingest(agy_dir=agy_dir, db_path=db)
            self.assertEqual(s2["ingested"], 0)
            self.assertEqual(s2["skipped"], 1)

            # Smoke test utils/h-audit-tools --json
            audit_path = Path(__file__).resolve().parent.parent / "utils" / "h-audit-tools"
            proc = subprocess.run(
                [sys.executable, str(audit_path), "--db", str(db), "--by-command", "--json"],
                check=True,
                capture_output=True,
                text=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual(data["mode"], "by_command")
            self.assertEqual(len(data["items"]), 2)

    def test_rules_core_under_budget(self) -> None:
        bill = collect_bill()
        self.assertLessEqual(bill["rules_total"], 300)
        self.assertEqual(bill["rules_status"], "OK")


if __name__ == "__main__":
    unittest.main()
