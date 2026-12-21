#!/usr/bin/env python3
"""Dispatcher for habstack agy plugin hooks (resolves symlinks safely, fails open)."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys

# Resolve symlinked plugin dirs back to habstack repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hooks.agy.common import emit_json, read_hook_stdin

ALLOWED = {
    "cache_guard": "hooks.agy.cache_guard",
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
        emit_json(result if isinstance(result, dict) else {})
    except Exception:
        emit_json({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
