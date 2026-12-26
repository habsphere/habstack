"""Unit and integration tests for habstack Slice 2 CLI tools and agy hooks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN = REPO_ROOT / "utils"
RUN_HOOK = REPO_ROOT / "hooks" / "agy" / "plugin" / "run_hook.py"


def _run_py(script: Path, args: list[str], stdin: str = "", cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, str(script), *args],
        input=stdin,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        env=full_env,
    )


def _write_transcript(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _iso_ago(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestSlice2CLI(unittest.TestCase):
    def test_h_handoff_write_validate_archive_and_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()

            # Valid write
            content = "# Handoff\ngoal: ship slice 2\nbranch: main\nstatus: GREEN\n"
            p1 = _run_py(BIN / "h-handoff", ["--cwd", str(proj), "--write"], stdin=content)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertIn("handoff ok", p1.stdout)

            # Validate OK
            pv = _run_py(BIN / "h-handoff", ["--cwd", str(proj), "--validate"])
            self.assertEqual(pv.returncode, 0)
            self.assertIn("OK", pv.stdout)

            # Reject >1800B
            big = content + ("x" * 2000) + "\n"
            pb = _run_py(BIN / "h-handoff", ["--cwd", str(proj), "--write"], stdin=big)
            self.assertNotEqual(pb.returncode, 0)
            self.assertIn("OVER", pb.stderr)

            # Reject >35L
            tall = content + ("- item\n" * 35)
            pt = _run_py(BIN / "h-handoff", ["--cwd", str(proj), "--write"], stdin=tall)
            self.assertNotEqual(pt.returncode, 0)
            self.assertIn("OVER", pt.stderr)

            # Extract from transcript rotates existing handoff
            tpath = Path(tmp) / "transcript_full.jsonl"
            _write_transcript(
                tpath,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\nFix parser edge case\n</USER_REQUEST>"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "content": "Patching parser now.",
                        "tool_calls": [
                            {"name": "edit_file", "args": {"Path": str(proj / "parser.py")}},
                            {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
                        ],
                    },
                    {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "ok"},
                    {"step_index": 3, "type": "GENERIC", "status": "ERROR", "exit_code": 1, "error": "1 failed"},
                ],
            )
            pe = _run_py(BIN / "h-handoff", ["--cwd", str(proj), "--from-transcript", str(tpath)])
            self.assertEqual(pe.returncode, 0, pe.stderr)
            self.assertIn("handoff extracted", pe.stdout)

            arch = list((proj / ".habstack" / "archive").glob("*.md"))
            self.assertEqual(len(arch), 1)
            extracted = (proj / ".habstack" / "handoff.md").read_text(encoding="utf-8")
            self.assertIn("Fix parser edge case", extracted)
            self.assertIn("parser.py", extracted)
            self.assertIn("1 failed", extracted)
            self.assertLessEqual(len(extracted.splitlines()), 35)
            self.assertLessEqual(len(extracted.encode("utf-8")), 1800)

    def test_h_brief_git_and_non_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nongit = Path(tmp) / "plain"
            nongit.mkdir()
            (nongit / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
            (nongit / ".habstack").mkdir()
            (nongit / ".habstack" / "handoff.md").write_text("# Handoff\ngoal: g\nstatus: ok\n", encoding="utf-8")
            p = _run_py(BIN / "h-brief", ["--cwd", str(nongit)])
            self.assertEqual(p.returncode, 0)
            self.assertIn("branch: nogit", p.stdout)
            self.assertIn("pytest", p.stdout)
            self.assertIn("--- handoff ---", p.stdout)
            repo_header = p.stdout.split("--- handoff ---", 1)[0].strip().splitlines()
            self.assertLessEqual(len(repo_header), 20)

    def test_h_brief_unmerged_and_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            origin = Path(tmp) / "origin.git"
            repo = Path(tmp) / "repo"
            subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
            (repo / "a.txt").write_text("1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=repo, check=True)
            subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=repo, check=True)

            # In sync, no unmerged branches -> neither label emitted
            p0 = _run_py(BIN / "h-brief", ["--cwd", str(repo)])
            self.assertEqual(p0.returncode, 0)
            self.assertNotIn("unmerged:", p0.stdout)
            self.assertNotIn("sync:", p0.stdout)

            # Create unmerged branch with 2 commits, then push 1 commit ahead on main
            subprocess.run(["git", "checkout", "-q", "-b", "feat/x"], cwd=repo, check=True)
            (repo / "x.txt").write_text("x1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "x1"], cwd=repo, check=True)
            (repo / "x.txt").write_text("x2\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "x2"], cwd=repo, check=True)
            subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
            (repo / "m.txt").write_text("m1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "m1"], cwd=repo, check=True)

            p1 = _run_py(BIN / "h-brief", ["--cwd", str(repo)])
            self.assertEqual(p1.returncode, 0)
            self.assertIn("sync: +1/-0", p1.stdout)
            self.assertIn("unmerged: feat/x (+2)", p1.stdout)
            self.assertLessEqual(len(p1.stdout.strip().splitlines()), 20)

    def test_h_outline_multilang_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            samples = {
                "a.py": "class Foo:\n    def bar(self, x: int) -> str:\n        return str(x)\n",
                "a.rs": "pub struct S {}\npub fn hello() -> i32 { 1 }\n",
                "a.go": "type Item struct{}\nfunc (i Item) Run() {}\n",
                "a.ts": "export interface Config {}\nexport function load(): void {}\n",
                "a.qml": "Item {\n  property int count: 0\n  function reset() {}\n}\n",
                "a.md": "# Title\n## Section\ntext\n",
                "a.unknownext": "header line\n  indented\nsecond_top\n",
            }
            for fname, body in samples.items():
                fp = d / fname
                fp.write_text(body, encoding="utf-8")
                p = _run_py(BIN / "h-outline", [str(fp)])
                self.assertEqual(p.returncode, 0, fname)
                self.assertIn(fname, p.stdout)
                self.assertIn("L1", p.stdout)

    def test_h_trim_and_h_diff(self) -> None:
        ansi = "\x1b[32mhello\x1b[0m\n\n\n\n" + "\n".join(f"line {i}" for i in range(120))
        p = _run_py(BIN / "h-trim", ["--max-bytes", "500", "--max-lines", "20"], stdin=ansi)
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("\x1b[", p.stdout)
        self.assertIn("cut]", p.stdout)
        self.assertLessEqual(len(p.stdout.encode("utf-8")), 560)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "package-lock.json").write_text("{\"a\":1}\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
            (repo / "package-lock.json").write_text("{\"a\":2}\n", encoding="utf-8")
            pd = _run_py(BIN / "h-diff", [], cwd=repo)
            self.assertEqual(pd.returncode, 0)
            self.assertIn("app.py", pd.stdout)
            self.assertNotIn("package-lock.json", pd.stdout)

    def test_h_md_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ok.md").write_text("# Ok\nshort\n", encoding="utf-8")
            self.assertEqual(_run_py(BIN / "h-md-lint", ["--cwd", str(root)]).returncode, 0)

            (root / "CLAUDE.md").write_text("a" * 2500, encoding="utf-8")
            (root / "diary.md").write_text("\n".join(f"- 2026-12-0{i} log" for i in range(1, 8)), encoding="utf-8")
            p = _run_py(BIN / "h-md-lint", ["--cwd", str(root)])
            self.assertEqual(p.returncode, 1)
            self.assertIn("OVER CLAUDE.md", p.stdout)
            self.assertIn("DIARY diary.md", p.stdout)

    def test_h_status_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "t.jsonl"
            _write_transcript(
                tp,
                [{"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 65000, "cache_read_tokens": 0, "created_at": _iso_ago(600)}],
            )
            p1 = _run_py(BIN / "h-status", ["--transcript", str(tp)])
            self.assertIn("TTL dead", p1.stdout)
            p2 = _run_py(BIN / "h-status", ["--transcript", str(tp), "--title"])
            self.assertTrue(p2.stdout.startswith("\033]0;habstack:"))

            _write_transcript(
                tp,
                [{"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 70000, "cache_read_tokens": 0, "created_at": _iso_ago(10)}],
            )
            p3 = _run_py(BIN / "h-status", ["--transcript", str(tp)])
            self.assertIn("warm", p3.stdout)

            _write_transcript(
                tp,
                [{"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 12000, "cache_read_tokens": 0, "created_at": _iso_ago(10)}],
            )
            p4 = _run_py(BIN / "h-status", ["--transcript", str(tp)])
            self.assertIn("ctx 12k ok", p4.stdout)

    def test_h_install_project_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            (proj / ".agents").mkdir(parents=True)
            existing_hooks = proj / ".agents" / "hooks.json"
            existing_hooks.write_text('{"keep":true}\n', encoding="utf-8")

            p_dry = _run_py(BIN / "h-install", [str(proj), "--dry-run"])
            self.assertEqual(p_dry.returncode, 0)
            self.assertFalse((proj / ".agents" / "plugins" / "habstack").exists())

            p_in = _run_py(BIN / "h-install", [str(proj)])
            self.assertEqual(p_in.returncode, 0)
            plug = proj / ".agents" / "plugins" / "habstack"
            self.assertTrue(plug.is_dir())
            self.assertFalse(plug.is_symlink())
            self.assertEqual(existing_hooks.read_text(encoding="utf-8"), '{"keep":true}\n')

            # Second run is a no-op (no unnecessary rewrites)
            p_again = _run_py(BIN / "h-install", [str(proj)])
            self.assertEqual(p_again.returncode, 0)
            self.assertIn("up to date", p_again.stdout)

            # hooks.json points to live habstack run_hook.py by absolute path
            hooks_cfg = json.loads((plug / "hooks.json").read_text(encoding="utf-8"))
            cmd = hooks_cfg["habstack"]["SessionStart"][0]["command"]
            self.assertIn(str(REPO_ROOT / "hooks" / "agy" / "plugin" / "run_hook.py"), cmd)
            hp = subprocess.run(
                cmd.split(),
                input=json.dumps({"cwd": str(proj)}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(hp.returncode, 0)
            data = json.loads(hp.stdout)
            self.assertIn("injectSteps", data)
            self.assertIn(f"utils: {BIN}", data["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Rules and skills are real files (no external symlinks)
            self.assertTrue((plug / "rules" / "AGENTS.md").is_file())
            self.assertFalse((plug / "rules" / "AGENTS.md").is_symlink())
            self.assertTrue((plug / "skills" / "model-router" / "SKILL.md").is_file())

            p_un = _run_py(BIN / "h-install", [str(proj), "--uninstall"])
            self.assertEqual(p_un.returncode, 0)
            self.assertFalse(plug.exists() or plug.is_symlink())

    def test_agy_hooks_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / "art"
            proj = Path(tmp) / "proj"
            proj.mkdir()
            tp = Path(tmp) / "transcript_full.jsonl"
            sample_file = proj / "code.py"
            sample_file.write_text("print('hi')\n", encoding="utf-8")

            # 1. cache_guard: idle >= 5m & ctx >= 50k -> terminate + auto-handoff
            _write_transcript(
                tp,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\nDo work\n</USER_REQUEST>"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 55000,
                        "cache_read_tokens": 0,
                        "created_at": _iso_ago(600),
                    },
                ],
            )
            base_payload = {
                "conversationId": "c1",
                "invocationNum": 0,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "continue",
                "cwd": str(proj),
            }
            out = json.loads(_run_py(RUN_HOOK, ["cache_guard"], stdin=json.dumps(base_payload)).stdout)
            self.assertEqual(out.get("terminationBehavior"), "terminate")
            self.assertIn("cache cold", out["injectSteps"][0]["errorMessage"]["userMessage"])
            self.assertTrue((proj / ".habstack" / "handoff.md").is_file())

            # [force] bypass
            force_p = dict(base_payload, lastUserInput="[force] continue")
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["cache_guard"], stdin=json.dumps(force_p)).stdout), {})

            # model_switch block on warm context
            _write_transcript(
                tp,
                [
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 55000,
                        "cache_read_tokens": 0,
                        "created_at": _iso_ago(10),
                    }
                ],
            )
            sw_p = dict(base_payload, modelName="gemini-4-hydrogen-medium")
            out_sw = json.loads(_run_py(RUN_HOOK, ["cache_guard"], stdin=json.dumps(sw_p)).stdout)
            self.assertEqual(out_sw.get("terminationBehavior"), "terminate")
            self.assertIn("model switch", out_sw["injectSteps"][0]["errorMessage"]["userMessage"])

            # 2. drift_guard: skip high-ctx fresh burst, warn at 80k+20t, snapshot at 80k+35t (0 LLM tokens), reset on CHECKPOINT
            _write_transcript(
                tp,
                [
                    {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 250000, "cache_read_tokens": 0}
                    for i in range(1, 11)
                ],
            )
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["drift_guard"], stdin=json.dumps(base_payload)).stdout), {})

            _write_transcript(
                tp,
                [
                    {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 85000, "cache_read_tokens": 0}
                    for i in range(1, 21)
                ],
            )
            d1 = json.loads(_run_py(RUN_HOOK, ["drift_guard"], stdin=json.dumps(base_payload)).stdout)
            self.assertEqual(d1["injectSteps"][0]["systemMessage"]["systemMessage"], "")
            self.assertIn("warn", d1["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["drift_guard"], stdin=json.dumps(base_payload)).stdout), {})

            _write_transcript(
                tp,
                [
                    {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 5000, "cache_read_tokens": 85000}
                    for i in range(1, 36)
                ],
            )
            d2 = json.loads(_run_py(RUN_HOOK, ["drift_guard"], stdin=json.dumps(base_payload)).stdout)
            self.assertEqual(d2["injectSteps"][0]["systemMessage"]["systemMessage"], "")
            self.assertIn("handoff saved", d2["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["drift_guard"], stdin=json.dumps(base_payload)).stdout), {})

            _write_transcript(
                tp,
                [{"step_index": 40, "type": "CHECKPOINT", "input_tokens": 1000, "cache_read_tokens": 0}]
                + [
                    {"step_index": 40 + i, "type": "PLANNER_RESPONSE", "input_tokens": 82000, "cache_read_tokens": 0}
                    for i in range(1, 21)
                ],
            )
            d3 = json.loads(_run_py(RUN_HOOK, ["drift_guard"], stdin=json.dumps(base_payload)).stdout)
            self.assertEqual(d3["injectSteps"][0]["systemMessage"]["systemMessage"], "")
            self.assertIn("warn", d3["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            # 3. dup_read_guard: first allow, dup deny, sub-range deny, allow after mtime change, allow after compaction
            r_payload = {
                "conversationId": "c1",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
                "stepIdx": 10,
                "toolCall": {"name": "read_file", "args": {"Path": str(sample_file), "StartLine": 1, "EndLine": 100}},
            }
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["dup_read_guard"], stdin=json.dumps(r_payload)).stdout)["decision"], "allow")
            deny1 = json.loads(_run_py(RUN_HOOK, ["dup_read_guard"], stdin=json.dumps(r_payload)).stdout)
            self.assertEqual(deny1["decision"], "deny")
            self.assertIn("dup read", deny1["reason"])

            sub_payload = dict(r_payload, toolCall={"name": "read_file", "args": {"Path": str(sample_file), "StartLine": 1, "EndLine": 10}})
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["dup_read_guard"], stdin=json.dumps(sub_payload)).stdout)["decision"], "deny")

            # Change file mtime -> allow
            time.sleep(0.02)
            sample_file.write_text("print('hi2')\n", encoding="utf-8")
            os.utime(sample_file, (time.time() + 2, time.time() + 2))
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["dup_read_guard"], stdin=json.dumps(r_payload)).stdout)["decision"], "allow")

            # Advance compaction step -> allow again
            _write_transcript(tp, [{"step_index": 20, "type": "CHECKPOINT", "input_tokens": 1000, "cache_read_tokens": 0}])
            self.assertEqual(json.loads(_run_py(RUN_HOOK, ["dup_read_guard"], stdin=json.dumps(r_payload)).stdout)["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
