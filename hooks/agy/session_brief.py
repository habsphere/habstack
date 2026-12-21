"""SessionStart hook: inject compact deterministic sit-rep via utils/h-brief."""

from __future__ import annotations

import subprocess
import sys

from hooks.agy.common import UTILS_DIR


def handle(payload: dict) -> dict:
    script = UTILS_DIR / "h-brief"
    if not script.is_file():
        return {}
    cmd = [sys.executable, str(script)]
    cwd = payload.get("cwd")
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
