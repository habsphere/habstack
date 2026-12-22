"""Parser for Minimax Code (`mcode`) JSONL session and observability logs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from telemetry.parsers.agy_log import summarize_command
from telemetry.schema import DEFAULT_WEIGHTS, HARNESS_WEIGHTS, compute_ewu

DEFAULT_MCODE_DIR = Path.home() / ".minimax" / "v2"


def parse_session_file(path: Path) -> dict[str, Any]:
    """Parse an mcode JSONL session or observability file into a normalized summary."""
    weights = HARNESS_WEIGHTS.get("mcode", DEFAULT_WEIGHTS)
    session_id = path.stem
    model = ""
    turns: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    events_count = 0
    totals = {
        "input_tokens": 0,
        "cache_write_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "ewu": 0.0,
    }

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            events_count += 1
            if rec.get("session_id") or rec.get("sessionId"):
                session_id = str(rec.get("session_id") or rec.get("sessionId"))
            if rec.get("model"):
                model = str(rec["model"])

            usage = rec.get("usage") if isinstance(rec.get("usage"), dict) else rec
            has_usage = any(
                k in usage
                for k in (
                    "input_tokens",
                    "prompt_tokens",
                    "cache_read_tokens",
                    "cache_read_input_tokens",
                    "output_tokens",
                    "completion_tokens",
                )
            )
            if has_usage:
                inp = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
                cw = int(usage.get("cache_write_tokens") or usage.get("cache_creation_input_tokens") or 0)
                cr = int(usage.get("cache_read_tokens") or usage.get("cache_read_input_tokens") or 0)
                out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                think = int(usage.get("thinking_tokens") or usage.get("reasoning_tokens") or 0)
                ewu = compute_ewu(inp, cw, cr, out, think, weights=weights)
                totals["input_tokens"] += inp
                totals["cache_write_tokens"] += cw
                totals["cache_read_tokens"] += cr
                totals["output_tokens"] += out
                totals["thinking_tokens"] += think
                totals["ewu"] += ewu
                turns.append({
                    "model": model,
                    "input_tokens": inp,
                    "cache_write_tokens": cw,
                    "cache_read_tokens": cr,
                    "output_tokens": out,
                    "thinking_tokens": think,
                    "ewu": round(float(ewu), 2),
                })

            tc = rec.get("tool_call") or rec.get("toolCall")
            if isinstance(tc, dict):
                tname = str(tc.get("name") or "")
                args = tc.get("args") or tc.get("input") or {}
                cmd = args.get("command") or args.get("CommandLine") or args.get("cmd") if isinstance(args, dict) else ""
                summary = summarize_command(str(cmd)) if cmd else tname
                tool_calls.append({"name": tname, "summary": summary})

    totals["ewu"] = round(float(totals["ewu"]), 2)
    return {
        "harness": "mcode",
        "session_id": session_id,
        "path": str(path),
        "model": model,
        "events_count": events_count,
        "turns": turns,
        "tool_calls": tool_calls,
        "totals": totals,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Parse mcode JSONL session/observability logs.")
    parser.add_argument("paths", nargs="*", type=Path, help="JSONL files (default: latest under ~/.minimax/v2).")
    parser.add_argument("--mcode-dir", type=Path, default=DEFAULT_MCODE_DIR)
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()

    files = list(args.paths)
    if not files and args.mcode_dir.is_dir():
        found = sorted(args.mcode_dir.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        files = found[: args.limit]
    for f in files:
        parsed = parse_session_file(f)
        t = parsed["totals"]
        print(
            f"mcode {parsed['session_id'][:16]} events={parsed['events_count']} "
            f"turns={len(parsed['turns'])} tools={len(parsed['tool_calls'])} ewu={t['ewu']:.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
