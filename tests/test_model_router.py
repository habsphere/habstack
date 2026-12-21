"""Unit tests for utils/h-route, telemetry/models.json, and model-router skill."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from telemetry.context_bill import collect_bill
from telemetry.schema import init_db

REPO_ROOT = Path(__file__).resolve().parent.parent
H_ROUTE = REPO_ROOT / "utils" / "h-route"
SKILL_PATH = REPO_ROOT / "skills" / "active" / "model-router" / "SKILL.md"
PLUGIN_SKILL_PATH = REPO_ROOT / "hooks" / "agy" / "plugin" / "skills" / "model-router" / "SKILL.md"


def _run_route(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(H_ROUTE), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _seed_db(db_path: Path, harness: str = "agy", cold_switches: int = 2, warm_switches: int = 2) -> None:
    conn = init_db(db_path)
    conn.execute(
        """
        INSERT INTO sessions (session_id, harness, title, workspace, source_path, started_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "secret-session-id-999",
            harness,
            "SUPER SECRET PROJECT TITLE",
            '["file:///home/secretuser/private-repo"]',
            "/home/secretuser/.private/transcript.jsonl",
            "2026-12-21T10:00:00Z",
        ),
    )
    turn_idx = 0

    def add_turn(model: str, uncached: int, cr: int, out: int, ctx: int) -> None:
        nonlocal turn_idx
        conn.execute(
            """
            INSERT INTO turns (
                session_id, turn_index, turn_type, model, uncached_input,
                cache_read_input, visible_output, thinking_output, context_tokens
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("secret-session-id-999", turn_idx, "PLANNER_RESPONSE", model, uncached, cr, out, 0, ctx),
        )
        turn_idx += 1

    # Initial warm turn on planner
    add_turn("planner-m", 20000, 0, 1000, 20000)
    add_turn("planner-m", 2500, 20000, 800, 22500)

    for _ in range(cold_switches):
        add_turn("exec-m", 50000, 0, 1200, 50000)
        add_turn("exec-m", 3000, 48000, 900, 51000)
        add_turn("planner-m", 4000, 49000, 700, 53000)

    for _ in range(warm_switches):
        add_turn("exec-m", 3200, 50000, 1100, 53200)
        add_turn("planner-m", 2800, 52000, 600, 54800)

    conn.execute(
        """
        INSERT INTO tool_calls (session_id, turn_index, tool_name, command_summary)
        VALUES (?, ?, ?, ?)
        """,
        ("secret-session-id-999", 0, "run_command", "secret-cmd --token=xyz"),
    )
    conn.commit()
    conn.close()


class ModelRouterTests(unittest.TestCase):
    def test_agy_fresh_high_build_selects_split_orch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_db = Path(td) / "missing.sqlite"
            proc = _run_route(
                ["--harness", "agy", "--task", "build", "--complexity", "high", "--files", "12", "--ctx", "0", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["tier"], "SPLIT_ORCH")
            self.assertEqual(data["confidence"], "exact")
            self.assertEqual(data["harness"], "agy")

    def test_agy_deep_ctx_debug_selects_balanced_solo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_db = Path(td) / "missing.sqlite"
            proc = _run_route(
                ["--harness", "agy", "--task", "debug", "--complexity", "med", "--ctx", "200000", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["tier"], "BALANCED_SOLO")

    def test_agy_deep_ctx_high_build_selects_deep_solo_with_new_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_db = Path(td) / "missing.sqlite"
            proc = _run_route(
                ["--harness", "agy", "--task", "build", "--complexity", "high", "--files", "12", "--ctx", "180000", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["tier"], "DEEP_SOLO")
            self.assertIsNotNone(data["hint"])
            self.assertIn("/new", data["hint"])

    def test_mechanical_task_selects_fast_solo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_db = Path(td) / "missing.sqlite"
            proc = _run_route(
                ["--harness", "agy", "--task", "mechanical", "--complexity", "med", "--ctx", "0", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["tier"], "FAST_SOLO")

    def test_claude_harness_uses_ratio_confidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_db = Path(td) / "missing.sqlite"
            proc = _run_route(
                ["--harness", "claude", "--task", "build", "--complexity", "high", "--files", "10", "--ctx", "0", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["harness"], "claude")
            self.assertEqual(data["confidence"], "ratio")

    def test_unknown_harness_fallback_and_ratio_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_db = Path(td) / "missing.sqlite"
            proc_h = _run_route(
                ["--harness", "future-harness", "--task", "build", "--complexity", "high", "--ctx", "0", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc_h.returncode, 0, proc_h.stderr)
            dh = json.loads(proc_h.stdout)
            self.assertEqual(dh["harness"], "generic")
            self.assertEqual(dh["confidence"], "heuristic")

            proc_r = _run_route(
                ["--harness", "future-harness", "--task", "build", "--complexity", "high", "--ratio", "4.0", "--ctx", "0", "--db", str(missing_db), "--json"]
            )
            self.assertEqual(proc_r.returncode, 0, proc_r.stderr)
            dr = json.loads(proc_r.stdout)
            self.assertEqual(dr["harness"], "generic")
            self.assertEqual(dr["confidence"], "ratio")
            self.assertEqual(dr["calibration"]["r_solo"], 4.0)

    def test_empirical_db_calibration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "ledger.sqlite"
            # 2 cold switches out of 8 total switches (2 cold*2 + 2 warm*2) = 0.25
            _seed_db(db, harness="agy", cold_switches=2, warm_switches=2)
            proc = _run_route(
                ["--harness", "agy", "--task", "build", "--complexity", "med", "--ctx", "50000", "--db", str(db), "--json"]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["calibration"]["source"], "db")
            self.assertEqual(data["calibration"]["switch_samples"], 8)
            self.assertAlmostEqual(data["calibration"]["cold_switch_rate"], 0.25, places=3)

    def test_export_priors_pii_free(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "ledger.sqlite"
            _seed_db(db, harness="agy", cold_switches=1, warm_switches=1)
            proc = _run_route(["--export-priors", "--db", str(db)])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = proc.stdout
            for secret in (
                "secret-session-id-999",
                "SUPER SECRET PROJECT TITLE",
                "secretuser",
                "private-repo",
                "transcript.jsonl",
                "secret-cmd",
                "token=xyz",
            ):
                self.assertNotIn(secret, out)
            data = json.loads(out)
            self.assertEqual(data["schema_version"], 1)
            self.assertTrue(len(data["priors"]) >= 2)
            expected_keys = {
                "harness",
                "model",
                "turns",
                "avg_ctx",
                "cache_hit_rate",
                "cold_switch_rate",
                "avg_out_per_turn",
                "median_warm_delta",
            }
            for item in data["priors"]:
                self.assertEqual(set(item.keys()), expected_keys)

    def test_skill_hygiene_and_plugin_link(self) -> None:
        self.assertTrue(SKILL_PATH.is_file())
        self.assertTrue(PLUGIN_SKILL_PATH.is_file())
        self.assertEqual(PLUGIN_SKILL_PATH.resolve(), SKILL_PATH.resolve())

        bill = collect_bill()
        skill_entries = [e for e in bill["entries"] if e["path"] == "skills/active/model-router/SKILL.md"]
        self.assertEqual(len(skill_entries), 1)
        self.assertEqual(skill_entries[0]["status"], "OK")
        self.assertLessEqual(skill_entries[0]["est_tokens"], 250)

        text = SKILL_PATH.read_text(encoding="utf-8").lower()
        forbidden = ("neon", "helium", "gemini", "claude", "opus", "sonnet", "haiku", "minimax", "codex", "gpt")
        for word in forbidden:
            self.assertIsNone(re.search(rf"\b{re.escape(word)}\b", text), f"found hardcoded vendor/model: {word}")


if __name__ == "__main__":
    unittest.main()
