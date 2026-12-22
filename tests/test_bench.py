"""Unit tests for bench/run_ab.py and frozen benchmark tasks."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from bench import run_ab


class TestBench(unittest.TestCase):
    def test_load_tasks_and_initial_setup_fails_grader(self) -> None:
        tasks = run_ab.load_tasks()
        ids = [t.id for t in tasks]
        self.assertGreaterEqual(len(tasks), 6)
        self.assertIn("t01-debug-off-by-one", ids)
        self.assertIn("t02-debug-regex-escape", ids)
        self.assertIn("t03-feature-ttl-cache", ids)
        self.assertIn("t04-refactor-split-parse", ids)
        self.assertIn("t05-multifile-noisy-tests", ids)
        self.assertIn("t06-multifile-debug-chain", ids)
        self.assertIn("t07-multiturn-noisy-repo", ids)

        mt = next(t for t in tasks if t.id == "t07-multiturn-noisy-repo")
        self.assertEqual(len(mt.prompts), 4)

        for task in tasks:
            passed, _ = run_ab.grade_worktree(task, task.path / "setup")
            self.assertFalse(passed, f"task {task.id} setup unexpectedly passed grader")

    def test_extract_agy_metrics_single_and_stream_json(self) -> None:
        single = json.dumps({
            "type": "result",
            "turns": 4,
            "usage": {"input_tokens": 1000, "cache_read_tokens": 2000, "output_tokens": 200},
        })
        ewu, turns = run_ab._extract_agy_metrics(single)
        self.assertEqual(turns, 4)
        self.assertGreater(ewu, 1000.0)

        stream = "\n".join([
            json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 500, "output_tokens": 100}),
            json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 600, "cache_read_tokens": 400, "output_tokens": 150}),
        ])
        ewu2, turns2 = run_ab._extract_agy_metrics(stream)
        self.assertEqual(turns2, 2)
        self.assertGreater(ewu2, 1100.0)

    def test_run_benchmark_mock_alternates_order_and_writes_scorecard(self) -> None:
        tasks = run_ab.load_tasks(only_ids=["t01-debug-off-by-one"])
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "results"
            summary, md, trials = run_ab.run_benchmark(
                tasks=tasks,
                trials_per_arm=2,
                driver_name="mock",
                results_dir=out_dir,
            )
            self.assertEqual(len(trials), 4)
            # Trial 0: vanilla then habstack; Trial 1: habstack then vanilla
            self.assertEqual([(t.trial, t.order, t.arm) for t in trials], [
                (0, 0, "vanilla"),
                (0, 1, "habstack"),
                (1, 0, "habstack"),
                (1, 1, "vanilla"),
            ])
            self.assertEqual(summary["overall"]["vanilla"]["median_ewu_all"], 2600.0)
            self.assertEqual(summary["overall"]["habstack"]["median_ewu_all"], 1800.0)
            self.assertIn("# habstack A/B Scorecard", md)
            self.assertTrue(list(out_dir.glob("*-mock.json")))
            self.assertTrue(list(out_dir.glob("*-mock.md")))

    def test_summarize_results_ewu_to_green_delta(self) -> None:
        rows = [
            run_ab.TrialResult("t1", "debug", "vanilla", 0, 0, True, 0, 2000.0, 5, 1.0, "PASS"),
            run_ab.TrialResult("t1", "debug", "habstack", 0, 1, True, 0, 1500.0, 3, 1.0, "PASS"),
        ]
        summary = run_ab.summarize_results(rows)
        self.assertEqual(summary["ewu_to_green_delta_pct"], -25.0)
        self.assertEqual(summary["overall"]["habstack"]["pass_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
