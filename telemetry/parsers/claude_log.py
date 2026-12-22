"""Parser for Claude Code (`~/.claude/projects/**/*.jsonl`) session logs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from telemetry.parsers.agy_log import summarize_command
from telemetry.schema import DEFAULT_WEIGHTS, HARNESS_WEIGHTS, compute_ewu

DEFAULT_CLAUDE_DIR = Path.home() / ".claude" / "projects"


def _summarize_tool(name: str, tool_input: dict[str, Any] | None) -> str:
    inp = tool_input if isinstance(tool_input, dict) else {}
    if name in {"Bash", "bash"}:
        return summarize_command(str(inp.get("command", "")))
    if name in {"Read", "Edit", "Write"} and inp.get("file_path"):
        p = Path(str(inp["file_path"]))
        return f"{name}:{p.suffix.lower() or '(noext)'}:{p.name}"
    return name


def parse_session_file(path: Path) -> dict[str, Any]:
    """Parse a single Claude Code JSONL session transcript into a normalized summary."""
    weights = HARNESS_WEIGHTS.get("claude", DEFAULT_WEIGHTS)
    session_id = path.stem
    model = ""
    cwd = ""
    turns: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    tool_result_chars: dict[str, int] = {}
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
            if rec.get("sessionId"):
                session_id = str(rec["sessionId"])
            if rec.get("cwd") and not cwd:
                cwd = str(rec["cwd"])

            rtype = rec.get("type")
            msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
            content = msg.get("content") if isinstance(msg.get("content"), list) else []

            if rtype == "assistant":
                if msg.get("model"):
                    model = str(msg["model"])
                usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                inp = int(usage.get("input_tokens") or 0)
                cw = int(usage.get("cache_creation_input_tokens") or 0)
                cr = int(usage.get("cache_read_input_tokens") or 0)
                out = int(usage.get("output_tokens") or 0)
                out_details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
                think = int(out_details.get("reasoning_tokens") or 0)
                ewu = compute_ewu(inp, cw, cr, out, think, weights=weights) if (inp or cw or cr or out or think) else 0.0

                if usage:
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
                        "timestamp": rec.get("timestamp", ""),
                    })

                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tname = str(block.get("name") or "")
                        tid = str(block.get("id") or "")
                        tinp = block.get("input") if isinstance(block.get("input"), dict) else {}
                        tool_calls.append({
                            "id": tid,
                            "name": tname,
                            "summary": _summarize_tool(tname, tinp),
                            "output_chars": 0,
                        })

            elif rtype == "user":
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tid = str(block.get("tool_use_id") or "")
                        rc = block.get("content")
                        if isinstance(rc, str):
                            chars = len(rc)
                        elif isinstance(rc, list):
                            chars = sum(len(str(x.get("text", ""))) for x in rc if isinstance(x, dict))
                        else:
                            chars = len(str(rc or ""))
                        if tid:
                            tool_result_chars[tid] = tool_result_chars.get(tid, 0) + chars

    for tc in tool_calls:
        if tc["id"] in tool_result_chars:
            tc["output_chars"] = tool_result_chars[tc["id"]]

    totals["ewu"] = round(float(totals["ewu"]), 2)
    return {
        "harness": "claude",
        "session_id": session_id,
        "path": str(path),
        "cwd": cwd,
        "model": model,
        "turns": turns,
        "tool_calls": tool_calls,
        "totals": totals,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Parse Claude Code JSONL session logs.")
    parser.add_argument("paths", nargs="*", type=Path, help="JSONL files (default: latest under ~/.claude/projects).")
    parser.add_argument("--claude-dir", type=Path, default=DEFAULT_CLAUDE_DIR)
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()

    files = list(args.paths)
    if not files and args.claude_dir.is_dir():
        found = sorted(args.claude_dir.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        files = found[: args.limit]
    for f in files:
        parsed = parse_session_file(f)
        t = parsed["totals"]
        print(
            f"claude {parsed['session_id'][:12]} model={parsed['model'] or '?'} "
            f"turns={len(parsed['turns'])} tools={len(parsed['tool_calls'])} ewu={t['ewu']:.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
