"""Pure-stdlib helpers for agy 5h/weekly quota usage and per-prompt EWU calculation."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import subprocess
import time

from telemetry.schema import HARNESS_WEIGHTS, compute_ewu


def parse_agy_usage_json(raw: str) -> dict[str, dict]:
    """Parse `agy usage --json` output into a dict keyed by bucket id."""
    if not raw:
        return {}
    start = raw.find("{")
    if start < 0:
        return {}
    try:
        data = json.loads(raw[start:])
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}

    groups = data.get("command", {}).get("data", {}).get("groups", [])
    if not isinstance(groups, list):
        return {}

    buckets: dict[str, dict] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "")
        for b in group.get("buckets") or []:
            if not isinstance(b, dict):
                continue
            bid = b.get("id")
            rem = b.get("remaining_fraction")
            if not bid or rem is None:
                continue
            try:
                rem_f = float(rem)
            except (TypeError, ValueError):
                continue
            buckets[str(bid)] = {
                "id": str(bid),
                "group": group_name,
                "window": str(b.get("window") or ""),
                "remaining_fraction": rem_f,
                "reset_time": str(b.get("reset_time") or ""),
            }
    return buckets


def fetch_agy_usage(timeout: float = 6.0, agy_bin: str = "agy") -> dict[str, dict] | None:
    """Fetch account quota buckets via `agy usage --json`; fail open returning None."""
    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    parsed = parse_agy_usage_json(proc.stdout)
    return parsed if parsed else None


def inspect_prompt_transcript(transcript_path: Path | None, since_step: int | None = None) -> dict:
    """Summarize prompt-level and session-level EWU/tokens from an agy JSONL transcript."""
    info: dict = {
        "last_user_step": None,
        "latest_planner_step": None,
        "latest_planner_has_tools": False,
        "last_context_tokens": 0,
        "session_ewu": 0.0,
        "session_calls": 0,
        "prompt_ewu": 0.0,
        "prompt_calls": 0,
        "prompt_input_tokens": 0,
        "prompt_cache_read_tokens": 0,
        "prompt_output_tokens": 0,
        "prompt_models": [],
    }
    if transcript_path is None or not transcript_path.is_file():
        return info

    records: list[dict] = []
    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict):
                    records.append(rec)
    except OSError:
        return info

    weights = HARNESS_WEIGHTS["agy"]
    last_user_step: int | None = None
    session_ewu = 0.0
    session_calls = 0
    last_context_tokens = 0
    latest_planner_step: int | None = None
    latest_planner_has_tools = False

    for rec in records:
        rtype = rec.get("type")
        step_idx = int(rec.get("step_index") or 0)
        if rtype == "USER_INPUT":
            if last_user_step is None or step_idx > last_user_step:
                last_user_step = step_idx
        elif rtype in {"PLANNER_RESPONSE", "CHECKPOINT"}:
            uncached_in = int(rec.get("input_tokens") or 0)
            cache_read = int(rec.get("cache_read_tokens") or 0)
            output_tok = int(rec.get("output_tokens") or 0)
            ewu = compute_ewu(
                uncached_input=uncached_in,
                cache_write_input=0,
                cache_read_input=cache_read,
                visible_output=output_tok,
                thinking_output=0,
                weights=weights,
            )
            session_ewu += ewu
            session_calls += 1
            last_context_tokens = uncached_in + cache_read
            if rtype == "PLANNER_RESPONSE":
                latest_planner_step = step_idx
                latest_planner_has_tools = bool(rec.get("tool_calls"))

    if since_step is not None:
        start_step = int(since_step)
    elif last_user_step is not None:
        start_step = last_user_step
    else:
        start_step = -1

    prompt_ewu = 0.0
    prompt_calls = 0
    prompt_input = 0
    prompt_cache_read = 0
    prompt_output = 0
    prompt_models: list[str] = []
    seen_models: set[str] = set()

    for rec in records:
        rtype = rec.get("type")
        if rtype not in {"PLANNER_RESPONSE", "CHECKPOINT"}:
            continue
        step_idx = int(rec.get("step_index") or 0)
        if step_idx <= start_step:
            continue
        uncached_in = int(rec.get("input_tokens") or 0)
        cache_read = int(rec.get("cache_read_tokens") or 0)
        output_tok = int(rec.get("output_tokens") or 0)
        ewu = compute_ewu(
            uncached_input=uncached_in,
            cache_write_input=0,
            cache_read_input=cache_read,
            visible_output=output_tok,
            thinking_output=0,
            weights=weights,
        )
        prompt_ewu += ewu
        prompt_calls += 1
        prompt_input += uncached_in
        prompt_cache_read += cache_read
        prompt_output += output_tok
        model = str(rec.get("model") or "").strip()
        if model and model not in seen_models:
            seen_models.add(model)
            prompt_models.append(model)

    info["last_user_step"] = last_user_step
    info["latest_planner_step"] = latest_planner_step
    info["latest_planner_has_tools"] = latest_planner_has_tools
    info["last_context_tokens"] = last_context_tokens
    info["session_ewu"] = round(session_ewu, 2)
    info["session_calls"] = session_calls
    info["prompt_ewu"] = round(prompt_ewu, 2)
    info["prompt_calls"] = prompt_calls
    info["prompt_input_tokens"] = prompt_input
    info["prompt_cache_read_tokens"] = prompt_cache_read
    info["prompt_output_tokens"] = prompt_output
    info["prompt_models"] = prompt_models
    return info


def _bucket_drop(before_b: dict | None, after_b: dict | None) -> float:
    if not before_b or not after_b:
        return 0.0
    b_rem = float(before_b.get("remaining_fraction") or 0.0)
    a_rem = float(after_b.get("remaining_fraction") or 0.0)
    b_reset = str(before_b.get("reset_time") or "")
    a_reset = str(after_b.get("reset_time") or "")
    if b_reset and a_reset and b_reset != a_reset and a_rem > b_rem:
        return 0.0
    return max(0.0, b_rem - a_rem)


def select_bucket_pair(
    before: dict | None,
    after: dict | None,
    models: list[str],
) -> tuple[str, str, str]:
    """Select (5h_id, weekly_id, label_prefix) from observed quota drop or model names."""
    if before and after:
        g_drop = _bucket_drop(before.get("gemini-5h"), after.get("gemini-5h"))
        tp_drop = _bucket_drop(before.get("3p-5h"), after.get("3p-5h"))
        if tp_drop > 1e-6 and tp_drop > g_drop:
            return ("3p-5h", "3p-weekly", "3p ")
        if g_drop > 1e-6:
            return ("gemini-5h", "gemini-weekly", "")

    for m in models:
        ml = m.lower()
        if any(tok in ml for tok in ("claude", "gpt", "codex", "o1", "o3", "o4")):
            return ("3p-5h", "3p-weekly", "3p ")
    return ("gemini-5h", "gemini-weekly", "")


def compute_bucket_delta(before_bucket: dict | None, after_bucket: dict | None) -> dict | None:
    """Compute percentage drop and remaining percentage for a single quota bucket."""
    if after_bucket is None:
        return None
    after_rem = float(after_bucket["remaining_fraction"])
    after_reset = str(after_bucket.get("reset_time") or "")
    if before_bucket is not None:
        before_rem = float(before_bucket["remaining_fraction"])
        before_reset = str(before_bucket.get("reset_time") or "")
        window_reset = bool(before_reset and after_reset and before_reset != after_reset and after_rem > before_rem)
        delta_pct: float | None = None if window_reset else max(0.0, (before_rem - after_rem) * 100.0)
    else:
        window_reset = False
        delta_pct = None
    return {
        "delta_pct": delta_pct,
        "remaining_pct": after_rem * 100.0,
        "reset_time": after_reset,
        "window_reset": window_reset,
    }


def format_reset_countdown(reset_time: str | None, now_ts: float | None = None) -> str:
    """Format an ISO reset timestamp as a compact countdown string."""
    if not reset_time:
        return ""
    try:
        dt = datetime.fromisoformat(str(reset_time).replace("Z", "+00:00"))
    except ValueError:
        return ""
    now = time.time() if now_ts is None else now_ts
    diff = int(dt.timestamp() - now)
    if diff <= 0:
        return "now"
    total_mins = diff // 60
    if total_mins < 60:
        return f"{total_mins}m"
    total_hrs = total_mins // 60
    mins = total_mins % 60
    if total_hrs < 24:
        return f"{total_hrs}h{mins}m" if mins else f"{total_hrs}h"
    days = total_hrs // 24
    hrs = total_hrs % 24
    return f"{days}d{hrs}h" if hrs else f"{days}d"


def format_ewu(val: float) -> str:
    """Format an EWU figure compactly."""
    if val >= 1_000_000:
        return f"{val / 1e6:.2f}M"
    if val >= 1_000:
        return f"{val / 1e3:.1f}k"
    return f"{val:.0f}"


def format_pct_delta(delta_pct: float) -> str:
    """Format a percentage drop cleanly."""
    if delta_pct <= 0.0:
        return "0.00%"
    if delta_pct < 0.01:
        return f"-{delta_pct:.3f}%"
    return f"-{delta_pct:.2f}%"


def is_quota_pending(
    prompt_info: dict,
    delta_5h: dict | None,
    delta_wk: dict | None,
) -> bool:
    """Return True when a non-empty prompt still shows 0.00% delta on 5h (and weekly if present)."""
    if int(prompt_info.get("prompt_calls") or 0) <= 0:
        return False
    if float(prompt_info.get("prompt_ewu") or 0.0) <= 0.0:
        return False
    if (
        delta_5h is None
        or delta_5h.get("delta_pct") is None
        or delta_5h.get("window_reset")
        or float(delta_5h["delta_pct"]) > 0.0
    ):
        return False
    if delta_wk is not None:
        if (
            delta_wk.get("delta_pct") is None
            or delta_wk.get("window_reset")
            or float(delta_wk["delta_pct"]) > 0.0
        ):
            return False
    return True


def format_usage_line(
    prompt_info: dict,
    delta_5h: dict | None,
    delta_wk: dict | None,
    bucket_prefix: str = "",
    now_ts: float | None = None,
    pending: bool = False,
) -> str:
    """Render a compact 1-line usage summary suitable for inline display."""
    calls = int(prompt_info.get("prompt_calls") or 0)
    call_word = "call" if calls == 1 else "calls"
    ctx_k = int(prompt_info.get("last_context_tokens") or 0) // 1000
    ewu_part = f"EWU {format_ewu(float(prompt_info.get('prompt_ewu') or 0.0))} ({calls} {call_word}, ctx {ctx_k}k)"

    if delta_5h is None:
        return f"usage: {ewu_part} | 5h n/a"

    cd = format_reset_countdown(delta_5h.get("reset_time"), now_ts=now_ts)
    reset_suffix = f", resets {cd}" if cd else ""
    if delta_5h["window_reset"]:
        p5 = f"{bucket_prefix}5h reset ({delta_5h['remaining_pct']:.1f}% left{reset_suffix})"
    elif delta_5h["delta_pct"] is not None:
        d5_label = "pending" if (pending and float(delta_5h["delta_pct"]) <= 0.0) else format_pct_delta(delta_5h["delta_pct"])
        p5 = f"{bucket_prefix}5h {d5_label} ({delta_5h['remaining_pct']:.1f}% left{reset_suffix})"
    else:
        p5 = f"{bucket_prefix}5h {delta_5h['remaining_pct']:.1f}% left" + (f" (resets {cd})" if cd else "")

    parts = [ewu_part, p5]
    if delta_wk is not None:
        if delta_wk["window_reset"]:
            pw = f"wk reset ({delta_wk['remaining_pct']:.1f}% left)"
        elif delta_wk["delta_pct"] is not None:
            dw_label = "pending" if (pending and float(delta_wk["delta_pct"]) <= 0.0) else format_pct_delta(delta_wk["delta_pct"])
            pw = f"wk {dw_label} ({delta_wk['remaining_pct']:.1f}% left)"
        else:
            pw = f"wk {delta_wk['remaining_pct']:.1f}% left"
        parts.append(pw)
    return "usage: " + " | ".join(parts)
