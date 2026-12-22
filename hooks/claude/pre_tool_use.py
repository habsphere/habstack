#!/usr/bin/env python3
"""Claude Code PreToolUse hook adapter: reuses hooks.agy.cmd_rewrite.rewrite_command."""

from __future__ import annotations

import os
from pathlib import Path
import sys

_env_root = os.environ.get("HABSTACK_REPO_ROOT")
REPO_ROOT = Path(_env_root).resolve() if _env_root else Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hooks.agy.cmd_rewrite import rewrite_command
from hooks.agy.common import emit_json, log_hook_event, read_hook_stdin


def handle(payload: dict) -> dict:
    tool_name = str(payload.get("tool_name") or "")
    if tool_name not in {"Bash", "bash"}:
        return {}
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cmd = tool_input.get("command")
    if not isinstance(cmd, str):
        return {}
    rewritten = rewrite_command(cmd)
    if not rewritten:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": {**tool_input, "command": rewritten},
        }
    }


def main() -> int:
    payload = read_hook_stdin()
    try:
        out = handle(payload)
        log_hook_event("claude_pre_tool_use", {"rewritten": bool(out)})
        emit_json(out)
    except Exception:
        emit_json({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
