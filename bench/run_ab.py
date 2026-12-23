#!/usr/bin/env python3
"""bench/run_ab.py: Harness-agnostic A/B benchmark runner (vanilla vs habstack).

Runs N >= 1 (default 3) trials per arm in isolated git worktrees, alternates
arm order to reduce cache-bleed/drift bias, grades each trial deterministically,
and writes timestamped JSON + Markdown scorecards to bench/results/.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from telemetry.schema import DEFAULT_WEIGHTS, HARNESS_WEIGHTS, compute_ewu

TASKS_DIR = REPO_ROOT / "bench" / "tasks"
RESULTS_DIR = REPO_ROOT / "bench" / "results"
UTILS_DIR = REPO_ROOT / "utils"
PLUGIN_SRC = REPO_ROOT / "hooks" / "agy" / "plugin"


@dataclass
class TaskSpec:
    id: str
    kind: str
    prompt: str
    grader: str
    timeout_s: int
    path: Path
    prompts: tuple[str, ...] = ()


@dataclass
class TrialResult:
    task_id: str
    task_kind: str
    arm: str
    trial: int
    order: int
    passed: bool
    exit_code: int
    ewu: float
    turns: int
    duration_s: float
    grader_output: str
    error: str = ""
    hook_hits: int = 0
    hook_rewrites: int = 0
    hook_brief_injected: int = 0
    effort_used: str = ""


def load_tasks(tasks_dir: Path = TASKS_DIR, only_ids: list[str] | None = None) -> list[TaskSpec]:
    specs: list[TaskSpec] = []
    if not tasks_dir.is_dir():
        return specs
    allow = set(only_ids) if only_ids else None
    for child in sorted(tasks_dir.iterdir()):
        manifest = child / "task.json"
        if not child.is_dir() or not manifest.is_file():
            continue
        data = json.loads(manifest.read_text(encoding="utf-8"))
        tid = str(data["id"])
        if allow is not None and tid not in allow:
            continue
        raw_prompts = data.get("prompts")
        if isinstance(raw_prompts, list) and raw_prompts:
            prompts = tuple(str(p) for p in raw_prompts)
            first_prompt = prompts[0]
        else:
            first_prompt = str(data["prompt"])
            prompts = (first_prompt,)
        specs.append(
            TaskSpec(
                id=tid,
                kind=str(data.get("kind", "feature")),
                prompt=first_prompt,
                grader=str(data.get("grader", "grade.py")),
                timeout_s=int(data.get("timeout_s", 180)),
                path=child,
                prompts=prompts,
            )
        )
    return specs


def init_task_repo(task: TaskSpec, base_dir: Path) -> Path:
    """Create a fresh base git repo containing task setup files (no graders)."""
    repo = base_dir / f"{task.id}-base"
    repo.mkdir(parents=True, exist_ok=True)
    setup_dir = task.path / "setup"
    if setup_dir.is_dir():
        for src in setup_dir.rglob("*"):
            if src.is_file():
                rel = src.relative_to(setup_dir)
                dst = repo / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "bench",
        "GIT_AUTHOR_EMAIL": "bench@local",
        "GIT_COMMITTER_NAME": "bench",
        "GIT_COMMITTER_EMAIL": "bench@local",
    }
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", f"seed {task.id}"], cwd=repo, check=True, env=env)
    return repo


def create_trial_worktree(
    base_repo: Path,
    worktree_path: Path,
    arm: str,
    driver_name: str = "agy",
    no_skills: bool = False,
    exclude_skills: set[str] | None = None,
) -> None:
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", str(worktree_path), "HEAD"],
        cwd=base_repo,
        check=True,
    )
    if arm != "habstack":
        return
    if driver_name == "claude":
        settings_dst = worktree_path / ".claude" / "settings.json"
        settings_dst.parent.mkdir(parents=True, exist_ok=True)
        hook_script = (REPO_ROOT / "hooks" / "claude" / "pre_tool_use.py").resolve()
        settings = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": f"python3 {hook_script}"}],
                    }
                ]
            }
        }
        settings_dst.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        rule_src = REPO_ROOT / "rules" / "core.md"
        if rule_src.is_file():
            (worktree_path / "CLAUDE.md").write_text(rule_src.read_text(encoding="utf-8"), encoding="utf-8")
        return
    if driver_name == "mcode":
        return
    if PLUGIN_SRC.is_dir():
        dst = worktree_path / ".agents" / "plugins" / "habstack"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            # Real directory copy: headless agy skips symlinked plugin dirs.
            shutil.copytree(PLUGIN_SRC, dst, symlinks=False)
        skills_dst = dst / "skills"
        if no_skills and skills_dst.exists():
            shutil.rmtree(skills_dst, ignore_errors=True)
        elif exclude_skills and skills_dst.is_dir():
            for name in exclude_skills:
                target = skills_dst / name
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)


def remove_trial_worktree(base_repo: Path, worktree_path: Path) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(worktree_path)],
        cwd=base_repo,
        capture_output=True,
    )
    if worktree_path.exists():
        shutil.rmtree(worktree_path, ignore_errors=True)


def grade_worktree(task: TaskSpec, worktree_path: Path) -> tuple[bool, str]:
    grader_path = task.path / task.grader
    if not grader_path.is_file():
        return False, f"missing grader: {grader_path}"
    proc = subprocess.run(
        [sys.executable, str(grader_path), str(worktree_path)],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
    )
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return proc.returncode == 0, out[:400]


def _extract_agy_metrics(stdout: str, harness: str = "agy") -> tuple[float, int]:
    """Parse agy JSON output for EWU and turn count; falls back to 0.0/1."""
    raw = (stdout or "").strip()
    if not raw:
        return 0.0, 0
    objs: list[dict] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            objs.append(parsed)
    except json.JSONDecodeError:
        for ln in raw.splitlines():
            ln = ln.strip()
            if ln.startswith("{") and ln.endswith("}"):
                try:
                    objs.append(json.loads(ln))
                except json.JSONDecodeError:
                    continue

    uncached = cache_w = cache_r = out_tok = think_tok = turns = 0
    for obj in objs:
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else obj
        if any(
            k in usage
            for k in (
                "input_tokens",
                "cache_read_tokens",
                "output_tokens",
                "prompt_tokens",
                "inputTokens",
                "cacheReadTokens",
                "outputTokens",
            )
        ):
            uncached += int(usage.get("input_tokens") or usage.get("prompt_tokens") or usage.get("inputTokens") or 0)
            cache_w += int(
                usage.get("cache_write_tokens")
                or usage.get("cache_creation_input_tokens")
                or usage.get("cacheWriteTokens")
                or 0
            )
            cache_r += int(
                usage.get("cache_read_tokens") or usage.get("cached_tokens") or usage.get("cacheReadTokens") or 0
            )
            out_tok += int(usage.get("output_tokens") or usage.get("completion_tokens") or usage.get("outputTokens") or 0)
            think_tok += int(usage.get("thinking_tokens") or usage.get("thinkingTokens") or 0)
        if isinstance(obj.get("num_turns"), int):
            turns = max(turns, obj["num_turns"])
        elif isinstance(obj.get("turns"), int):
            turns = max(turns, obj["turns"])
        elif obj.get("type") in {"PLANNER_RESPONSE", "assistant", "result"}:
            turns += 1
    ewu = compute_ewu(
        uncached_input=uncached,
        cache_write_input=cache_w,
        cache_read_input=cache_r,
        visible_output=out_tok,
        thinking_output=think_tok,
        weights=HARNESS_WEIGHTS.get(harness, DEFAULT_WEIGHTS),
    )
    return round(float(ewu), 2), max(turns, 1 if objs else 0)


def _read_hook_stats(hook_log: Path | None) -> tuple[int, int, int]:
    if not hook_log or not hook_log.is_file():
        return 0, 0, 0
    hits = rewrites = briefs = 0
    for ln in hook_log.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError:
            continue
        hits += 1
        if rec.get("rewritten"):
            rewrites += 1
        if rec.get("hook") == "session_brief" and rec.get("injected"):
            briefs += 1
    return hits, rewrites, briefs


def _extract_conversation_id(stdout: str) -> str:
    raw = (stdout or "").strip()
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return str(parsed.get("conversation_id") or parsed.get("conversationId") or "")
    except json.JSONDecodeError:
        for ln in raw.splitlines():
            ln = ln.strip()
            if ln.startswith("{") and ln.endswith("}"):
                try:
                    parsed = json.loads(ln)
                    cid = str(parsed.get("conversation_id") or parsed.get("conversationId") or "")
                    if cid:
                        return cid
                except json.JSONDecodeError:
                    continue
    return ""


def run_agy_driver(
    task: TaskSpec,
    worktree_path: Path,
    arm: str,
    model: str | None = None,
    effort: str | None = None,
    hook_log: Path | None = None,
) -> tuple[int, float, int, str]:
    """Execute one headless agy trial (single- or multi-turn) inside worktree_path."""
    env = dict(os.environ)
    env["HABSTACK_BENCH_ARM"] = arm
    if arm == "habstack":
        env["PATH"] = f"{UTILS_DIR}:{env.get('PATH', '')}"
        env["HABSTACK_REPO_ROOT"] = str(REPO_ROOT)
        env["HABSTACK_USAGE_SKIP_RPC"] = "1"
        env["HABSTACK_USAGE_BG_SETTLE"] = "0"
        if hook_log is not None:
            env["HABSTACK_HOOK_LOG"] = str(hook_log)

    prompt_list = task.prompts or (task.prompt,)
    conv_id = ""
    total_ewu = 0.0
    total_turns = 0
    for idx, prompt in enumerate(prompt_list):
        cmd = [
            "agy",
            "--output-format",
            "json",
            "--no-server",
            "--mode",
            "accept-edits",
            "--dangerously-skip-permissions",
            "--print-timeout",
            f"{task.timeout_s}s",
        ]
        if arm == "vanilla":
            cmd.append("--disable-slash-commands")
        if model:
            cmd.extend(["--model", model])
        if effort:
            cmd.extend(["--effort", effort])
        if idx > 0 and conv_id:
            cmd.extend(["--conversation", conv_id])
        cmd.extend(["-p", prompt])

        try:
            proc = subprocess.run(
                cmd,
                cwd=worktree_path,
                env=env,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=task.timeout_s + 30,
            )
        except FileNotFoundError:
            return 127, round(total_ewu, 2), total_turns, "agy binary not found"
        except subprocess.TimeoutExpired:
            return 124, round(total_ewu, 2), total_turns, "timeout"

        ewu, turns = _extract_agy_metrics(proc.stdout, harness="agy")
        total_ewu += ewu
        total_turns += turns
        if not conv_id:
            conv_id = _extract_conversation_id(proc.stdout)
        if proc.returncode != 0:
            err = (proc.stderr or "").strip()[:300]
            return proc.returncode, round(total_ewu, 2), total_turns, err

    return 0, round(total_ewu, 2), total_turns, ""


def run_mock_driver(
    task: TaskSpec,
    worktree_path: Path,
    arm: str,
    model: str | None = None,
    effort: str | None = None,
    hook_log: Path | None = None,
) -> tuple[int, float, int, str]:
    """Deterministic offline driver for runner verification (--dry-run)."""
    _ = (worktree_path, model)
    n_prompts = max(1, len(task.prompts or (task.prompt,)))
    if arm == "habstack" and hook_log is not None:
        hook_log.write_text(
            json.dumps({"hook": "cmd_rewrite", "rewritten": True, "injected": False}) + "\n",
            encoding="utf-8",
        )
    base_ewu = 1400.0 if (arm == "habstack" and effort == "low") else (1800.0 if arm == "habstack" else 2600.0)
    ewu = round(base_ewu * n_prompts, 2)
    turns = (3 if arm == "habstack" else 5) * n_prompts
    return 0, ewu, turns, ""


def run_claude_driver(
    task: TaskSpec,
    worktree_path: Path,
    arm: str,
    model: str | None = None,
    effort: str | None = None,
    hook_log: Path | None = None,
) -> tuple[int, float, int, str]:
    """Execute one headless Claude Code trial (single- or multi-turn) inside worktree_path."""
    env = dict(os.environ)
    env["HABSTACK_BENCH_ARM"] = arm
    if arm == "habstack":
        env["PATH"] = f"{UTILS_DIR}:{env.get('PATH', '')}"
        env["HABSTACK_REPO_ROOT"] = str(REPO_ROOT)
        if hook_log is not None:
            env["HABSTACK_HOOK_LOG"] = str(hook_log)

    prompt_list = task.prompts or (task.prompt,)
    session_id = ""
    total_ewu = 0.0
    total_turns = 0
    for idx, prompt in enumerate(prompt_list):
        cmd = [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--dangerously-skip-permissions",
        ]
        if model:
            cmd.extend(["--model", model])
        if effort:
            cmd.extend(["--effort", effort])
        if idx > 0 and session_id:
            cmd.extend(["--resume", session_id])
        cmd.append(prompt)
        try:
            proc = subprocess.run(
                cmd,
                cwd=worktree_path,
                env=env,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=task.timeout_s + 30,
            )
        except FileNotFoundError:
            return 127, round(total_ewu, 2), total_turns, "claude binary not found"
        except subprocess.TimeoutExpired:
            return 124, round(total_ewu, 2), total_turns, "timeout"
        ewu, turns = _extract_agy_metrics(proc.stdout, harness="claude")
        total_ewu += ewu
        total_turns += turns
        if not session_id:
            session_id = _extract_conversation_id(proc.stdout)
            if not session_id:
                try:
                    parsed = json.loads((proc.stdout or "").strip() or "{}")
                    if isinstance(parsed, dict):
                        session_id = str(parsed.get("session_id") or parsed.get("sessionId") or "")
                except json.JSONDecodeError:
                    pass
        if proc.returncode != 0:
            return proc.returncode, round(total_ewu, 2), total_turns, (proc.stderr or "").strip()[:300]
    return 0, round(total_ewu, 2), total_turns, ""


def run_mcode_driver(
    task: TaskSpec,
    worktree_path: Path,
    arm: str,
    model: str | None = None,
    effort: str | None = None,
    hook_log: Path | None = None,
) -> tuple[int, float, int, str]:
    """Execute one headless mcode exec trial (single- or multi-turn) inside worktree_path."""
    env = dict(os.environ)
    env["HABSTACK_BENCH_ARM"] = arm
    if arm == "habstack":
        env["PATH"] = f"{UTILS_DIR}:{env.get('PATH', '')}"
        env["HABSTACK_REPO_ROOT"] = str(REPO_ROOT)
        if hook_log is not None:
            env["HABSTACK_HOOK_LOG"] = str(hook_log)

    prompt_list = task.prompts or (task.prompt,)
    total_ewu = 0.0
    total_turns = 0
    for idx, prompt in enumerate(prompt_list):
        cmd = [
            "mcode",
            "exec",
            "--cwd",
            str(worktree_path),
            "--permission",
            "full",
            "--output-format",
            "json",
            "--timeout",
            f"{task.timeout_s}s",
        ]
        if model:
            cmd.extend(["--model", model])
        if effort:
            cmd.extend(["--effort", effort])
        if idx > 0:
            cmd.append("--continue")
        cmd.append(prompt)
        try:
            proc = subprocess.run(
                cmd,
                cwd=worktree_path,
                env=env,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=task.timeout_s + 30,
            )
        except FileNotFoundError:
            return 127, round(total_ewu, 2), total_turns, "mcode binary not found"
        except subprocess.TimeoutExpired:
            return 124, round(total_ewu, 2), total_turns, "timeout"
        ewu, turns = _extract_agy_metrics(proc.stdout, harness="mcode")
        total_ewu += ewu
        total_turns += turns or 1
        if proc.returncode != 0:
            return proc.returncode, round(total_ewu, 2), total_turns, (proc.stderr or "").strip()[:300]
    return 0, round(total_ewu, 2), total_turns, ""


DRIVERS: dict[str, Callable[..., tuple[int, float, int, str]]] = {
    "agy": run_agy_driver,
    "claude": run_claude_driver,
    "mcode": run_mcode_driver,
    "mock": run_mock_driver,
}


def summarize_results(trials: list[TrialResult]) -> dict:
    """Aggregate pass rates and median EWU-to-Green by arm and by task."""
    def _stats(rows: list[TrialResult]) -> dict:
        if not rows:
            return {
                "n": 0,
                "passed": 0,
                "pass_rate": 0.0,
                "median_ewu_green": None,
                "median_ewu_all": None,
                "median_turns": None,
                "hook_hits": 0,
                "hook_rewrites": 0,
                "hook_briefs": 0,
            }
        passed_rows = [r for r in rows if r.passed]
        return {
            "n": len(rows),
            "passed": len(passed_rows),
            "pass_rate": round(len(passed_rows) / len(rows), 3),
            "median_ewu_green": round(statistics.median(r.ewu for r in passed_rows), 2) if passed_rows else None,
            "median_ewu_all": round(statistics.median(r.ewu for r in rows), 2),
            "median_turns": round(statistics.median(r.turns for r in rows), 1),
            "hook_hits": sum(r.hook_hits for r in rows),
            "hook_rewrites": sum(r.hook_rewrites for r in rows),
            "hook_briefs": sum(r.hook_brief_injected for r in rows),
        }

    overall = {arm: _stats([t for t in trials if t.arm == arm]) for arm in ("vanilla", "habstack")}
    v_ewu = overall["vanilla"]["median_ewu_green"]
    h_ewu = overall["habstack"]["median_ewu_green"]
    ewu_delta_pct = round(((h_ewu - v_ewu) / v_ewu) * 100.0, 1) if (v_ewu and h_ewu is not None) else None

    task_ids = sorted({t.task_id for t in trials})
    per_task = {}
    for tid in task_ids:
        per_task[tid] = {
            arm: _stats([t for t in trials if t.task_id == tid and t.arm == arm])
            for arm in ("vanilla", "habstack")
        }

    paired_v: list[float] = []
    paired_h: list[float] = []
    pass_regressions: list[str] = []
    for tid, arms in per_task.items():
        v_ok = [t.ewu for t in trials if t.task_id == tid and t.arm == "vanilla" and t.passed]
        h_ok = [t.ewu for t in trials if t.task_id == tid and t.arm == "habstack" and t.passed]
        if arms["habstack"]["pass_rate"] < arms["vanilla"]["pass_rate"]:
            pass_regressions.append(tid)
        if v_ok and h_ok:
            paired_v.extend(v_ok)
            paired_h.extend(h_ok)
    paired_delta_pct = None
    if paired_v and paired_h:
        pv, ph = statistics.median(paired_v), statistics.median(paired_h)
        if pv:
            paired_delta_pct = round(((ph - pv) / pv) * 100.0, 1)

    order_medians = {}
    for arm in ("vanilla", "habstack"):
        order_medians[arm] = {}
        for ord_idx in (0, 1):
            xs = [t.ewu for t in trials if t.arm == arm and t.order == ord_idx and t.passed]
            order_medians[arm][str(ord_idx)] = round(statistics.median(xs), 2) if xs else None

    return {
        "overall": overall,
        "ewu_to_green_delta_pct": ewu_delta_pct,
        "paired_ewu_delta_pct": paired_delta_pct,
        "pass_regressions": pass_regressions,
        "order_medians": order_medians,
        "per_task": per_task,
    }


def render_scorecard_md(meta: dict, summary: dict) -> str:
    def _fmt(v) -> str:
        return "-" if v is None else str(v)

    lines = [
        f"# habstack A/B Scorecard ({meta['timestamp']})",
        "",
        f"- driver: `{meta['driver']}` | trials/arm: `{meta['trials']}` | tasks: `{len(summary['per_task'])}`",
    ]
    if meta.get("model"):
        lines.append(f"- model: `{meta['model']}` | effort: `{meta.get('effort') or 'default'}`")
    if meta.get("no_skills"):
        lines.append("- ablation: `no-skills`")
    elif meta.get("exclude_skills"):
        lines.append(f"- ablation: `exclude={','.join(meta['exclude_skills'])}`")
    lines.extend([
        "",
        "## Overall",
        "",
        "| Arm | Pass Rate | Median EWU-to-Green | Median EWU (all) | Median Turns |",
        "| --- | --- | --- | --- | --- |",
    ])
    for arm in ("vanilla", "habstack"):
        s = summary["overall"][arm]
        pr = f"{s['passed']}/{s['n']} ({int(round(s['pass_rate'] * 100))}%)" if s["n"] else "-"
        lines.append(
            f"| {arm} | {pr} | {_fmt(s['median_ewu_green'])} | {_fmt(s['median_ewu_all'])} | {_fmt(s['median_turns'])} |"
        )
    delta = summary["ewu_to_green_delta_pct"]
    if delta is not None:
        lines.append(f"\nEWU-to-Green delta (habstack vs vanilla): `{delta:+.1f}%`")
    pdelta = summary.get("paired_ewu_delta_pct")
    if pdelta is not None and pdelta != delta:
        lines.append(f"Paired EWU-to-Green delta (both arms pass): `{pdelta:+.1f}%`")
    if summary.get("pass_regressions"):
        lines.append(f"Pass regressions: `{', '.join(summary['pass_regressions'])}`")
    om = summary.get("order_medians") or {}
    if om:
        v0, v1 = _fmt(om.get("vanilla", {}).get("0")), _fmt(om.get("vanilla", {}).get("1"))
        h0, h1 = _fmt(om.get("habstack", {}).get("0")), _fmt(om.get("habstack", {}).get("1"))
        lines.append(f"Order medians (order 0 / 1): vanilla=`{v0} / {v1}` habstack=`{h0} / {h1}`")
    hs = summary["overall"]["habstack"]
    lines.append(
        f"Hook telemetry (habstack): hits=`{hs['hook_hits']}` rewrites=`{hs['hook_rewrites']}` briefs=`{hs['hook_briefs']}`"
    )

    lines.extend([
        "",
        "## Per Task",
        "",
        "| Task | Vanilla Pass | Habstack Pass | Vanilla EWU | Habstack EWU |",
        "| --- | --- | --- | --- | --- |",
    ])
    for tid, arms in summary["per_task"].items():
        v, h = arms["vanilla"], arms["habstack"]
        vp = f"{v['passed']}/{v['n']}"
        hp = f"{h['passed']}/{h['n']}"
        lines.append(f"| {tid} | {vp} | {hp} | {_fmt(v['median_ewu_all'])} | {_fmt(h['median_ewu_all'])} |")
    return "\n".join(lines) + "\n"


def _route_effort(task: TaskSpec, arm: str, explicit_effort: str | None, auto_route: bool) -> str | None:
    if explicit_effort:
        return explicit_effort
    if auto_route and arm == "habstack":
        return "low" if "multifile" not in task.id else "medium"
    return None


def run_benchmark(
    tasks: list[TaskSpec],
    trials_per_arm: int = 3,
    driver_name: str = "agy",
    model: str | None = None,
    effort: str | None = None,
    auto_route: bool = False,
    cooldown_s: float = 0.0,
    results_dir: Path | None = RESULTS_DIR,
    no_skills: bool = False,
    exclude_skills: list[str] | None = None,
    warmup: bool = False,
) -> tuple[dict, str, list[TrialResult]]:
    driver = DRIVERS[driver_name]
    all_results: list[TrialResult] = []
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    excl_set = set(exclude_skills or [])

    with tempfile.TemporaryDirectory(prefix="habstack-bench-") as tmp:
        tmp_path = Path(tmp)
        if warmup and tasks:
            warm_task = TaskSpec(
                id="warmup",
                kind="warmup",
                prompt="Reply ok. Do not edit files.",
                grader=tasks[0].grader,
                timeout_s=60,
                path=tasks[0].path,
                prompts=("Reply ok. Do not edit files.",),
            )
            warm_repo = init_task_repo(warm_task, tmp_path)
            warm_wt = tmp_path / "warmup-wt"
            create_trial_worktree(warm_repo, warm_wt, "vanilla", driver_name=driver_name)
            try:
                driver(warm_task, warm_wt, "vanilla", model=model, effort=effort, hook_log=None)
            finally:
                remove_trial_worktree(warm_repo, warm_wt)
        for task in tasks:
            base_repo = init_task_repo(task, tmp_path)
            for trial_idx in range(trials_per_arm):
                # Alternate arm order each trial to mitigate cache-bleed / drift bias.
                arms = ("vanilla", "habstack") if trial_idx % 2 == 0 else ("habstack", "vanilla")
                for order, arm in enumerate(arms):
                    wt_path = tmp_path / f"{task.id}-{arm}-t{trial_idx}"
                    hook_log = tmp_path / f"{task.id}-{arm}-t{trial_idx}.hooks.jsonl" if arm == "habstack" else None
                    effort_used = _route_effort(task, arm, effort, auto_route)
                    create_trial_worktree(
                        base_repo,
                        wt_path,
                        arm,
                        driver_name=driver_name,
                        no_skills=no_skills,
                        exclude_skills=excl_set,
                    )
                    t0 = time.monotonic()
                    try:
                        rc, ewu, turns, err = driver(
                            task, wt_path, arm, model=model, effort=effort_used, hook_log=hook_log
                        )
                        passed, grader_out = grade_worktree(task, wt_path)
                    finally:
                        dur = round(time.monotonic() - t0, 2)
                        remove_trial_worktree(base_repo, wt_path)
                    hits, rewrites, briefs = _read_hook_stats(hook_log)
                    all_results.append(
                        TrialResult(
                            task_id=task.id,
                            task_kind=task.kind,
                            arm=arm,
                            trial=trial_idx,
                            order=order,
                            passed=passed,
                            exit_code=rc,
                            ewu=ewu,
                            turns=turns,
                            duration_s=dur,
                            grader_output=grader_out,
                            error=err,
                            hook_hits=hits,
                            hook_rewrites=rewrites,
                            hook_brief_injected=briefs,
                            effort_used=effort_used or "",
                        )
                    )
                    if cooldown_s > 0:
                        time.sleep(cooldown_s)

    summary = summarize_results(all_results)
    meta = {
        "timestamp": ts,
        "driver": driver_name,
        "trials": trials_per_arm,
        "model": model,
        "effort": effort,
        "auto_route": auto_route,
        "no_skills": no_skills,
        "exclude_skills": sorted(excl_set),
    }
    md = render_scorecard_md(meta, summary)

    if results_dir is not None:
        results_dir.mkdir(parents=True, exist_ok=True)
        payload = {"meta": meta, "summary": summary, "trials": [asdict(r) for r in all_results]}
        (results_dir / f"{ts}-{driver_name}.json").write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
        (results_dir / f"{ts}-{driver_name}.md").write_text(md, encoding="utf-8")

    return summary, md, all_results


def main() -> int:
    parser = argparse.ArgumentParser(description="Run vanilla vs habstack A/B benchmark.")
    parser.add_argument("--driver", choices=sorted(DRIVERS), default="agy")
    parser.add_argument("--dry-run", action="store_true", help="Alias for --driver mock.")
    parser.add_argument("--trials", type=int, default=3, help="Trials per arm (default: 3).")
    parser.add_argument("--tasks", nargs="*", help="Subset of task IDs to run.")
    parser.add_argument("--model", default=None)
    parser.add_argument("--effort", default=None)
    parser.add_argument("--auto-route", action="store_true", help="Route simple habstack tasks to --effort low.")
    parser.add_argument("--no-skills", action="store_true", help="Ablate all skills from habstack arm.")
    parser.add_argument("--exclude-skill", action="append", default=[], help="Ablate a named skill (repeatable).")
    parser.add_argument("--warmup", action="store_true", help="Run 1 throwaway warmup prompt to reduce cold-cache bias.")
    parser.add_argument("--cooldown-s", type=float, default=0.0)
    parser.add_argument("--no-write", action="store_true", help="Do not write scorecard files.")
    args = parser.parse_args()

    driver_name = "mock" if args.dry_run else args.driver
    tasks = load_tasks(only_ids=args.tasks)
    if not tasks:
        sys.stderr.write("no benchmark tasks found\n")
        return 2

    _, md, _ = run_benchmark(
        tasks=tasks,
        trials_per_arm=args.trials,
        driver_name=driver_name,
        model=args.model,
        effort=args.effort,
        auto_route=args.auto_route,
        cooldown_s=args.cooldown_s,
        results_dir=None if args.no_write else RESULTS_DIR,
        no_skills=args.no_skills,
        exclude_skills=args.exclude_skill,
        warmup=args.warmup,
    )
    sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
