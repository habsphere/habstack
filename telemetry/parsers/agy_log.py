"""Parser for Antigravity CLI (`agy`) local transcript_full.jsonl logs."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from telemetry.attribution import annotate_turns, attribute_tool_calls
from telemetry.schema import DEFAULT_DB_PATH, HARNESS_WEIGHTS, compute_ewu, init_db

DEFAULT_AGY_DIR = Path.home() / ".gemini" / "antigravity-cli"
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_WRAPPER_LINE_RE = re.compile(r"^(Created At|Completed At):\s+")
_TWO_WORD_CMDS = {"git", "npm", "pnpm", "yarn", "cargo", "go", "docker", "uv", "pip", "pip3", "apt", "systemctl"}


def strip_wrapper_headers(content: str) -> str:
    """Strip leading repeated 'Created At:' / 'Completed At:' wrapper lines from GENERIC content."""
    if not content:
        return ""
    lines = content.splitlines()
    i = 0
    while i < len(lines) and _WRAPPER_LINE_RE.match(lines[i]):
        i += 1
    return "\n".join(lines[i:])


def summarize_command(command_line: str) -> str:
    """Extract a concise primary command verb from a shell command string."""
    cmd = (command_line or "").strip()
    if not cmd:
        return "run_command"

    # Take first meaningful segment after skipping leading cd ... &&
    segments = [s.strip() for s in re.split(r"&&|;", cmd) if s.strip()]
    target = segments[0]
    for seg in segments:
        if re.match(r"^cd\s+", seg):
            continue
        target = seg
        break

    # Handle heredoc or pipe: only look at left side of pipe
    target = target.split("|", 1)[0].strip()
    tokens = target.split()
    idx = 0
    while idx < len(tokens) and _ENV_ASSIGN_RE.match(tokens[idx]):
        idx += 1
    if idx >= len(tokens):
        return "shell"

    verb = Path(tokens[idx]).name
    if verb in _TWO_WORD_CMDS and idx + 1 < len(tokens):
        sub = tokens[idx + 1]
        if not sub.startswith("-") and len(sub) <= 24:
            return f"{verb} {sub}"
    if verb == "python3" and idx + 2 < len(tokens) and tokens[idx + 1] == "-m":
        return f"python3 -m {tokens[idx + 2][:32]}"
    if verb == "python3" and idx + 1 < len(tokens) and tokens[idx + 1] == "-":
        return "python3 (heredoc)"
    return verb[:40]


def summarize_tool_call(tool_name: str, args: dict | None) -> str:
    """Create a concise grouping key for a tool call."""
    args = args if isinstance(args, dict) else {}
    if tool_name == "run_command":
        return summarize_command(str(args.get("CommandLine", "")))
    if tool_name in {"read_file", "edit_file", "write_file"}:
        path_str = str(args.get("Path", ""))
        if path_str:
            p = Path(path_str)
            ext = p.suffix.lower() or "(noext)"
            return f"{tool_name}:{ext}:{p.name}"
        return tool_name
    if tool_name == "search_web":
        return "search_web"
    return tool_name


def load_conversation_metadata(agy_dir: Path) -> dict[str, dict]:
    """Read optional metadata from conversation_summaries.db in read-only mode."""
    db_file = agy_dir / "conversation_summaries.db"
    if not db_file.is_file():
        return {}
    meta: dict[str, dict] = {}
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT conversation_id, title, workspace_uris, parent_conversation_id, nesting_depth
            FROM conversation_summaries
            """
        ).fetchall()
        for r in rows:
            meta[str(r["conversation_id"])] = {
                "title": r["title"] or "",
                "workspace": r["workspace_uris"] or "",
                "parent_session_id": r["parent_conversation_id"] or None,
                "nesting_depth": int(r["nesting_depth"] or 0),
            }
        conn.close()
    except sqlite3.Error:
        return {}
    return meta


def find_transcript_files(agy_dir: Path) -> list[tuple[str, Path]]:
    """Find (session_id, transcript_path) preferring transcript_full.jsonl over transcript.jsonl."""
    brain_dir = agy_dir / "brain"
    if not brain_dir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for session_dir in sorted(brain_dir.iterdir()):
        if not session_dir.is_dir():
            continue
        logs_dir = session_dir / ".system_generated" / "logs"
        full_path = logs_dir / "transcript_full.jsonl"
        compact_path = logs_dir / "transcript.jsonl"
        if full_path.is_file():
            found.append((session_dir.name, full_path))
        elif compact_path.is_file():
            found.append((session_dir.name, compact_path))
    return found


def parse_transcript_file(
    session_id: str,
    transcript_path: Path,
    metadata: dict | None = None,
    ongoing_minutes: int = 15,
    now_ts: float | None = None,
) -> dict:
    """Parse a single agy transcript JSONL file into normalized session, turns, tool_calls."""
    weights = HARNESS_WEIGHTS["agy"]
    metadata = metadata or {}
    now_ts = time.time() if now_ts is None else now_ts
    mtime = transcript_path.stat().st_mtime
    is_ongoing = 1 if (now_ts - mtime) <= ongoing_minutes * 60 else 0

    records: list[dict] = []
    with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    turns: list[dict] = []
    tool_calls: list[dict] = []
    model_counts: Counter[str] = Counter()
    turn_index = 0
    started_at: str | None = None
    ended_at: str | None = None

    idx = 0
    total_records = len(records)
    while idx < total_records:
        rec = records[idx]
        rec_type = str(rec.get("type", ""))
        ts = rec.get("created_at")
        if ts:
            if started_at is None:
                started_at = str(ts)
            ended_at = str(ts)

        if rec_type in {"PLANNER_RESPONSE", "CHECKPOINT"}:
            turn_index += 1
            uncached_in = int(rec.get("input_tokens") or 0)
            cache_read = int(rec.get("cache_read_tokens") or 0)
            output_tok = int(rec.get("output_tokens") or 0)
            model = rec.get("model") or None
            if model:
                model_counts[str(model)] += 1

            thinking_text = rec.get("thinking") or ""
            content_text = rec.get("content") or ""
            context_tokens = uncached_in + cache_read
            ewu = compute_ewu(
                uncached_input=uncached_in,
                cache_write_input=0,
                cache_read_input=cache_read,
                visible_output=output_tok,
                thinking_output=0,
                weights=weights,
            )

            turns.append(
                {
                    "session_id": session_id,
                    "turn_index": turn_index,
                    "step_index": rec.get("step_index"),
                    "turn_type": "checkpoint" if rec_type == "CHECKPOINT" else "planner",
                    "model": model,
                    "timestamp": ts,
                    "uncached_input": uncached_in,
                    "cache_write_input": 0,
                    "cache_read_input": cache_read,
                    "visible_output": output_tok,
                    "thinking_output": 0,
                    "thinking_chars": len(thinking_text) if isinstance(thinking_text, str) else 0,
                    "content_chars": len(content_text) if isinstance(content_text, str) else 0,
                    "context_tokens": context_tokens,
                    "ewu": round(ewu, 2),
                }
            )

            if rec_type == "PLANNER_RESPONSE":
                tcs = rec.get("tool_calls") or []
                generic_results: list[dict] = []
                j = idx + 1
                while j < total_records and str(records[j].get("type", "")) == "GENERIC":
                    generic_results.append(records[j])
                    j += 1

                for tc_i, tc in enumerate(tcs):
                    tc = tc if isinstance(tc, dict) else {}
                    t_name = str(tc.get("name") or "unknown")
                    t_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    gen = generic_results[tc_i] if tc_i < len(generic_results) else None

                    raw_content = str(gen.get("content") or "") if gen else ""
                    stripped = strip_wrapper_headers(raw_content)
                    if gen and not stripped and gen.get("error"):
                        stripped = str(gen.get("error"))
                    tool_bytes = len(stripped.encode("utf-8"))
                    tool_arg_bytes = len(json.dumps(t_args, ensure_ascii=False).encode("utf-8"))
                    est_tokens = math.ceil(tool_bytes / 4) if tool_bytes > 0 else 0

                    tool_calls.append(
                        {
                            "session_id": session_id,
                            "turn_index": turn_index,
                            "step_index": gen.get("step_index") if gen else rec.get("step_index"),
                            "tool_name": t_name,
                            "command_summary": summarize_tool_call(t_name, t_args),
                            "status": gen.get("status") if gen else None,
                            "exit_code": gen.get("exit_code") if gen else None,
                            "tool_bytes": tool_bytes,
                            "tool_arg_bytes": tool_arg_bytes,
                            "est_tokens": est_tokens,
                            "timestamp": (gen.get("created_at") if gen else None) or ts,
                        }
                    )

                idx = j
                continue

        idx += 1

    annotate_turns(turns)
    attribute_tool_calls(turns, tool_calls, weights=weights)

    total_uncached = sum(t["uncached_input"] for t in turns)
    total_cache_read = sum(t["cache_read_input"] for t in turns)
    total_output = sum(t["visible_output"] for t in turns)
    total_ewu = round(sum(t["ewu"] for t in turns), 2)
    denom = total_uncached + total_cache_read
    cache_hit_rate = round(total_cache_read / denom, 4) if denom > 0 else 0.0
    peak_context = max((t["context_tokens"] for t in turns), default=0)
    compaction_count = sum(t["compaction_event"] for t in turns)
    cache_bust_count = sum(t["cache_miss_reset"] for t in turns)
    primary_model = model_counts.most_common(1)[0][0] if model_counts else None

    session = {
        "session_id": session_id,
        "harness": "agy",
        "title": metadata.get("title") or "",
        "workspace": metadata.get("workspace") or "",
        "parent_session_id": metadata.get("parent_session_id"),
        "nesting_depth": int(metadata.get("nesting_depth") or 0),
        "primary_model": primary_model,
        "started_at": started_at,
        "ended_at": ended_at,
        "is_ongoing": is_ongoing,
        "turn_count": len(turns),
        "compaction_count": compaction_count,
        "cache_bust_count": cache_bust_count,
        "peak_context_tokens": peak_context,
        "total_uncached_input": total_uncached,
        "total_cache_write_input": 0,
        "total_cache_read_input": total_cache_read,
        "total_visible_output": total_output,
        "total_thinking_output": 0,
        "total_ewu": total_ewu,
        "cache_hit_rate": cache_hit_rate,
        "source_path": str(transcript_path),
        "source_mtime": mtime,
    }

    return {"session": session, "turns": turns, "tool_calls": tool_calls}


def ingest(
    agy_dir: Path = DEFAULT_AGY_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    force: bool = False,
    ongoing_minutes: int = 15,
) -> dict:
    """Ingest all discovered agy transcripts into ledger.sqlite."""
    conn = init_db(db_path)
    metadata_map = load_conversation_metadata(agy_dir)
    transcripts = find_transcript_files(agy_dir)

    ingested = 0
    skipped = 0
    total_turns = 0
    total_tool_calls = 0

    for session_id, t_path in transcripts:
        mtime = t_path.stat().st_mtime
        if not force:
            row = conn.execute(
                "SELECT source_mtime FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is not None and row["source_mtime"] is not None and abs(float(row["source_mtime"]) - mtime) < 1e-6:
                skipped += 1
                continue

        parsed = parse_transcript_file(
            session_id=session_id,
            transcript_path=t_path,
            metadata=metadata_map.get(session_id),
            ongoing_minutes=ongoing_minutes,
        )
        s = parsed["session"]
        with conn:
            conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, harness, title, workspace, parent_session_id, nesting_depth,
                    primary_model, started_at, ended_at, is_ongoing, turn_count,
                    compaction_count, cache_bust_count, peak_context_tokens,
                    total_uncached_input, total_cache_write_input, total_cache_read_input,
                    total_visible_output, total_thinking_output, total_ewu, cache_hit_rate,
                    source_path, source_mtime
                ) VALUES (
                    :session_id, :harness, :title, :workspace, :parent_session_id, :nesting_depth,
                    :primary_model, :started_at, :ended_at, :is_ongoing, :turn_count,
                    :compaction_count, :cache_bust_count, :peak_context_tokens,
                    :total_uncached_input, :total_cache_write_input, :total_cache_read_input,
                    :total_visible_output, :total_thinking_output, :total_ewu, :cache_hit_rate,
                    :source_path, :source_mtime
                )
                """,
                s,
            )
            if parsed["turns"]:
                conn.executemany(
                    """
                    INSERT INTO turns (
                        session_id, turn_index, step_index, turn_type, model, timestamp,
                        uncached_input, cache_write_input, cache_read_input,
                        visible_output, thinking_output, thinking_chars, content_chars,
                        context_tokens, compaction_event, cache_miss_reset, ewu
                    ) VALUES (
                        :session_id, :turn_index, :step_index, :turn_type, :model, :timestamp,
                        :uncached_input, :cache_write_input, :cache_read_input,
                        :visible_output, :thinking_output, :thinking_chars, :content_chars,
                        :context_tokens, :compaction_event, :cache_miss_reset, :ewu
                    )
                    """,
                    parsed["turns"],
                )
            if parsed["tool_calls"]:
                conn.executemany(
                    """
                    INSERT INTO tool_calls (
                        session_id, turn_index, step_index, tool_name, command_summary,
                        status, exit_code, tool_bytes, tool_arg_bytes, est_tokens, eviction_turn,
                        lifetime_turns, cache_miss_recharges, realized_ewu, timestamp
                    ) VALUES (
                        :session_id, :turn_index, :step_index, :tool_name, :command_summary,
                        :status, :exit_code, :tool_bytes, :tool_arg_bytes, :est_tokens, :eviction_turn,
                        :lifetime_turns, :cache_miss_recharges, :realized_ewu, :timestamp
                    )
                    """,
                    parsed["tool_calls"],
                )
        ingested += 1
        total_turns += len(parsed["turns"])
        total_tool_calls += len(parsed["tool_calls"])

    conn.close()
    return {
        "ingested": ingested,
        "skipped": skipped,
        "total_turns": total_turns,
        "total_tool_calls": total_tool_calls,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest agy transcript logs into ledger.sqlite.")
    parser.add_argument("--agy-dir", type=Path, default=DEFAULT_AGY_DIR)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--force", action="store_true", help="Re-ingest even if mtime unchanged.")
    parser.add_argument("--ongoing-minutes", type=int, default=15)
    args = parser.parse_args()

    stats = ingest(
        agy_dir=args.agy_dir,
        db_path=args.db,
        force=args.force,
        ongoing_minutes=args.ongoing_minutes,
    )
    print(
        f"agy_log: ingested={stats['ingested']} skipped={stats['skipped']} "
        f"turns={stats['total_turns']} tool_calls={stats['total_tool_calls']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
