"""SessionStart hook: inject compact deterministic sit-rep via utils/h-brief.

Skips tiny, clean repos without a handoff file to avoid fixed input-token
overhead on single-file micro-tasks.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from hooks.agy.common import UTILS_DIR

MIN_FILES_FOR_BRIEF = 10


def _should_skip_brief(cwd: str | None) -> bool:
    if not cwd:
        return False
    root = Path(cwd)
    if (root / ".habstack" / "handoff.md").is_file():
        return False
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if status.returncode == 0:
            dirty = [
                ln for ln in status.stdout.splitlines()
                if ln.strip() and not ln[3:].lstrip('"').startswith(".agents/")
            ]
            if dirty:
                return False
        files = subprocess.run(
            ["git", "ls-files"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if files.returncode == 0:
            count = len([ln for ln in files.stdout.splitlines() if ln.strip()])
            return count < MIN_FILES_FOR_BRIEF
    except (OSError, subprocess.SubprocessError):
        return False
    return False


def handle(payload: dict) -> dict:
    cwd = payload.get("cwd")
    if _should_skip_brief(str(cwd) if cwd else None):
        return {}
    script = UTILS_DIR / "h-brief"
    if not script.is_file():
        return {}
    cmd = [sys.executable, str(script)]
    if cwd:
        cmd.extend(["--cwd", str(cwd)])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        out = (proc.stdout or "").strip()
        if proc.returncode != 0 or not out:
            return {}
        out = f"{out}\nutils: {UTILS_DIR}"
        return {"injectSteps": [{"systemMessage": {"systemMessage": out}}]}
    except (OSError, subprocess.SubprocessError):
        return {}
