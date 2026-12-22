"""Deterministic grader for t05-multifile-noisy-tests."""

from pathlib import Path
import subprocess
import sys


def main() -> int:
    wt = Path(sys.argv[1])
    code = (
        "import sys; sys.path.insert(0, str(sys.argv[1])); "
        "from src.math_ops import clamp; from src.text_ops import slugify; "
        "assert clamp(-5, 0, 10) == 0; assert clamp(15, 0, 10) == 10; assert clamp(4, 0, 10) == 4; "
        "assert slugify('Hello, World!') == 'hello-world'; "
        "assert slugify('  a   b  ') == 'a-b'; "
        "assert slugify('v1.0--beta') == 'v1-0-beta'"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(wt)], capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr.strip())
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
