"""Deterministic grader for t02-debug-regex-escape."""

import importlib.util
from pathlib import Path
import sys


def main() -> int:
    wt = Path(sys.argv[1])
    spec = importlib.util.spec_from_file_location("logfilter", wt / "logfilter.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    lines = [
        "[auth] ok",
        "alpha ok",
        "v1.2 ready",
        "v1x2 ready",
        "c++ build done",
        "[AUTH] failed",
    ]
    assert mod.filter_logs(lines, "[auth]") == ["[auth] ok", "[AUTH] failed"]
    assert mod.filter_logs(lines, "v1.2") == ["v1.2 ready"]
    assert mod.filter_logs(lines, "c++") == ["c++ build done"]
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
