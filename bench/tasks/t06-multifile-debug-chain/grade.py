"""Deterministic grader for t06-multifile-debug-chain."""

from pathlib import Path
import subprocess
import sys


def main() -> int:
    wt = Path(sys.argv[1])
    proc = subprocess.run(
        [sys.executable, "run_pipeline.py"],
        cwd=wt,
        capture_output=True,
        text=True,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and "count=3" in out and "total_ms=4500" in out:
        print("PASS")
        return 0
    print(f"FAIL rc={proc.returncode} out={out!r}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
