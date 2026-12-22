"""Deterministic grader for t04-refactor-split-parse."""

import ast
import importlib.util
from pathlib import Path
import sys


def main() -> int:
    wt = Path(sys.argv[1])
    path = wt / "durations.py"
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "parse_duration" in funcs, "missing parse_duration"
    for caller in ("timeout_seconds", "retry_delay_seconds"):
        assert caller in funcs
        calls = [
            n.func.id
            for n in ast.walk(funcs[caller])
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        ]
        assert "parse_duration" in calls, f"{caller} must call parse_duration"

    spec = importlib.util.spec_from_file_location("durations", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.parse_duration("10s") == 10
    assert mod.parse_duration("2m") == 120
    assert mod.parse_duration("1h") == 3600
    assert mod.timeout_seconds("5m") == 300
    assert mod.retry_delay_seconds("15s") == 15
    try:
        mod.parse_duration("5d")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for 5d")
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
