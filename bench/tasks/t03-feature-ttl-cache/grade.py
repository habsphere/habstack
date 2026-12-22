"""Deterministic grader for t03-feature-ttl-cache."""

import importlib.util
from pathlib import Path
import sys


class _FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def main() -> int:
    wt = Path(sys.argv[1])
    spec = importlib.util.spec_from_file_location("cache", wt / "cache.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    clk = _FakeClock()
    c = mod.TTLCache(ttl_s=10.0, max_size=2, clock=clk)
    c.set("a", 1)
    clk.t = 2.0
    c.set("b", 2)
    assert c.get("a") == 1  # refreshes a as most-recently-used
    c.set("c", 3)  # should evict b (LRU)
    assert c.get("b") is None
    assert c.get("a") == 1
    assert c.get("c") == 3
    assert len(c) == 2

    clk.t = 15.0  # a and c both expired
    assert c.get("a") is None
    assert c.get("c", "miss") == "miss"
    assert len(c) == 0
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
