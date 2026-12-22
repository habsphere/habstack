"""Shared helpers for Antigravity CLI (agy) hooks."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO_ROOT = Path(__file__).resolve().parents[2]
UTILS_DIR = REPO_ROOT / "utils"


def read_hook_stdin() -> dict:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def emit_json(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def log_hook_event(hook_name: str, result: dict | None = None, detail: str = "") -> None:
    """Append a lightweight NDJSON line when HABSTACK_HOOK_LOG is set (benchmark/debug)."""
    log_path = os.environ.get("HABSTACK_HOOK_LOG")
    if not log_path:
        return
    rec = {
        "hook": hook_name,
        "ts": round(time.time(), 3),
        "decision": (result or {}).get("decision", ""),
        "injected": bool((result or {}).get("injectSteps")),
        "rewritten": bool((result or {}).get("overwrite")),
        "detail": detail[:120],
    }
    try:
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except OSError:
        pass


def resolve_transcript_path(payload: dict) -> Path | None:
    tp = payload.get("transcriptPath")
    if not tp:
        return None
    p = Path(str(tp))
    if p.name == "transcript.jsonl":
        full = p.with_name("transcript_full.jsonl")
        if full.is_file():
            return full
    return p if p.is_file() else None


def inspect_transcript(transcript_path: Path | None) -> dict:
    info = {
        "last_context_tokens": 0,
        "last_model": "",
        "last_timestamp_epoch": 0.0,
        "last_compaction_step": 0,
        "turn_count": 0,
        "epoch_turns": 0,
        "epoch_cache_read_tokens": 0,
        "epoch_cache_read_ewu": 0.0,
        "last_record_type": "",
        "last_seq": 0,
        "last_user_seq": 0,
        "last_planner_seq": 0,
    }
    if transcript_path is None or not transcript_path.is_file():
        return info

    prev_ctx = 0
    seq = 0
    with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            seq += 1
            rtype = rec.get("type")
            step_idx = int(rec.get("step_index") or 0)
            info["last_record_type"] = str(rtype or "")
            info["last_seq"] = seq
            if rtype == "USER_INPUT":
                info["last_user_seq"] = seq
            elif rtype == "CHECKPOINT":
                info["last_compaction_step"] = step_idx
                info["turn_count"] += 1
                info["epoch_turns"] = 0
                info["epoch_cache_read_tokens"] = 0
                prev_ctx = int(rec.get("input_tokens") or 0) + int(rec.get("cache_read_tokens") or 0)
                info["last_context_tokens"] = prev_ctx
            elif rtype == "PLANNER_RESPONSE":
                info["last_planner_seq"] = seq
                info["turn_count"] += 1
                cache_read = int(rec.get("cache_read_tokens") or 0)
                ctx = int(rec.get("input_tokens") or 0) + cache_read
                if prev_ctx >= 10000 and ctx < prev_ctx * 0.70:
                    info["last_compaction_step"] = step_idx
                    info["epoch_turns"] = 0
                    info["epoch_cache_read_tokens"] = 0
                info["epoch_turns"] += 1
                info["epoch_cache_read_tokens"] += cache_read
                prev_ctx = ctx
                info["last_context_tokens"] = ctx
                if rec.get("model"):
                    info["last_model"] = str(rec["model"])
                ts = rec.get("created_at")
                if ts:
                    try:
                        info["last_timestamp_epoch"] = datetime.fromisoformat(
                            str(ts).replace("Z", "+00:00")
                        ).timestamp()
                    except ValueError:
                        pass
    info["epoch_cache_read_ewu"] = round(info["epoch_cache_read_tokens"] * 0.1, 2)
    if info["last_timestamp_epoch"] == 0.0:
        try:
            info["last_timestamp_epoch"] = transcript_path.stat().st_mtime
        except OSError:
            pass
    return info


def state_path(artifact_dir: str | None, conversation_id: str) -> Path:
    safe_id = "".join(c for c in (conversation_id or "default") if c.isalnum() or c in "-_")[:64]
    if artifact_dir:
        return Path(artifact_dir) / "scratch" / ".habstack_hook_state.json"
    return Path("/tmp") / f"habstack_hook_{safe_id}.json"


def load_state(artifact_dir: str | None, conversation_id: str) -> tuple[Path, dict]:
    sp = state_path(artifact_dir, conversation_id)
    if sp.is_file():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return sp, data
        except (OSError, json.JSONDecodeError):
            pass
    return sp, {}


def save_state(sp: Path, state: dict) -> None:
    tmp = sp.parent / f".{sp.name}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        sp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, sp)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def run_handoff_extract(transcript_path: Path | None, cwd: str | None) -> bool:
    if transcript_path is None or not transcript_path.is_file():
        return False
    script = UTILS_DIR / "h-handoff"
    if not script.is_file():
        return False
    cmd = [sys.executable, str(script), "--from-transcript", str(transcript_path)]
    if cwd:
        cmd.extend(["--cwd", str(cwd)])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
