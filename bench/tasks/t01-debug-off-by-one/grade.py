"""Deterministic grader for t01-debug-off-by-one."""

from pathlib import Path
import importlib.util
import sys


def main() -> int:
    wt = Path(sys.argv[1])
    spec = importlib.util.spec_from_file_location("paginate", wt / "paginate.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    items = [1, 2, 3, 4, 5]
    assert mod.paginate(items, 1, 2) == {"items": [1, 2], "page": 1, "has_next": True}
    assert mod.paginate(items, 2, 2) == {"items": [3, 4], "page": 2, "has_next": True}
    assert mod.paginate(items, 3, 2) == {"items": [5], "page": 3, "has_next": False}
    assert mod.paginate([1, 2, 3, 4], 2, 2) == {"items": [3, 4], "page": 2, "has_next": False}
    assert mod.paginate([], 1, 2) == {"items": [], "page": 1, "has_next": False}
    assert mod.paginate(items, 4, 2) == {"items": [], "page": 4, "has_next": False}
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
