#!/usr/bin/env python3
"""Dispatcher for habstack agy plugin hooks (resolves symlinks safely, fails open)."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys

# Resolve symlinked or copied plugin dirs back to habstack repo root
_env_root = os.environ.get("HABSTACK_REPO_ROOT")
REPO_ROOT = Path(_env_root).resolve() if _env_root else Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hooks.agy.common import emit_json, log_hook_event, read_hook_stdin

ALLOWED = {
    "cache_guard": "hooks.agy.cache_guard",
    "cmd_rewrite": "hooks.agy.cmd_rewrite",
    "drift_guard": "hooks.agy.drift_guard",
    "dup_read_guard": "hooks.agy.dup_read_guard",
    "session_brief": "hooks.agy.session_brief",
    "usage_meter": "hooks.agy.usage_meter",
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ALLOWED:
        emit_json({})
        return 0
    payload = read_hook_stdin()
    try:
        mod = importlib.import_module(ALLOWED[sys.argv[1]])
        result = mod.handle(payload)
        out = result if isinstance(result, dict) else {}
        log_hook_event(sys.argv[1], out)
        emit_json(out)
    except Exception:
        emit_json({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
