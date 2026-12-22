#!/usr/bin/env python3
"""Minimax Code (mcode) PreToolUse hook adapter: reuses hooks.agy.cmd_rewrite.rewrite_command."""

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

_SHELL_TOOLS = {"Bash", "bash", "run_command", "shell", "execute"}
_CMD_KEYS = ("command", "CommandLine", "cmd")


def handle(payload: dict) -> dict:
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(payload.get("tool_name") or tc.get("name") or "")
    if tool_name not in _SHELL_TOOLS:
        return {"decision": "allow"}
    args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else (tc.get("args") or {})
    if not isinstance(args, dict):
        return {"decision": "allow"}
    for key in _CMD_KEYS:
        cmd = args.get(key)
        if isinstance(cmd, str):
            rewritten = rewrite_command(cmd)
            if rewritten:
                return {"decision": "allow", "overwrite": {key: rewritten}}
            return {"decision": "allow"}
    return {"decision": "allow"}


def main() -> int:
    payload = read_hook_stdin()
    try:
        out = handle(payload)
        log_hook_event("mcode_pre_tool_use", out)
        emit_json(out)
    except Exception:
        emit_json({"decision": "allow"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
