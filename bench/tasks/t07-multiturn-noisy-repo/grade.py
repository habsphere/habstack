"""Deterministic grader for t07-multiturn-noisy-repo."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    wt = Path(sys.argv[1]).resolve()
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=wt,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        sys.stderr.write("unittest failed\n" + (proc.stdout + proc.stderr)[-400:])
        return 1

    check_code = (
        "import sys; sys.path.insert(0, '.'); "
        "from ledger.money import round_cents, clamp_amount; "
        "from ledger.fees import compute_fee; "
        "from ledger.transfers import validate_transfer; "
        "assert round_cents(1.005) == 1.01, f'round_cents(1.005)={round_cents(1.005)}'; "
        "assert round_cents(2.345) == 2.35, f'round_cents(2.345)={round_cents(2.345)}'; "
        "assert clamp_amount(5.0, 0.0, 10.0) == 5.0; "
        "assert clamp_amount(-1.0, 0.0, 10.0) == 0.0; "
        "assert clamp_amount(25.0, 0.0, 10.0) == 10.0; "
        "assert compute_fee(100.0, 2.5) == 2.5; "
        "assert validate_transfer(50.0, 100.0) == 50.0; "
        "raised = False\n"
        "try:\n"
        "    validate_transfer(-5.0, 100.0)\n"
        "except ValueError:\n"
        "    raised = True\n"
        "assert raised, 'negative transfer must raise ValueError'; "
        "raised2 = False\n"
        "try:\n"
        "    validate_transfer(150.0, 100.0)\n"
        "except ValueError:\n"
        "    raised2 = True\n"
        "assert raised2, 'over-limit transfer must raise ValueError'; "
        "print('PASS')"
    )
    chk = subprocess.run([sys.executable, "-c", check_code], cwd=wt, capture_output=True, text=True, timeout=15)
    if chk.returncode != 0:
        sys.stderr.write("grader assertions failed:\n" + (chk.stdout + chk.stderr))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
