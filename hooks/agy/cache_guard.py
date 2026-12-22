"""PreInvocation hook: block dead-TTL or model-switch resumes on fat contexts (0 LLM tokens)."""

from __future__ import annotations

import os
import time

from hooks.agy.common import inspect_transcript, resolve_transcript_path, run_handoff_extract


def handle(payload: dict, now_ts: float | None = None) -> dict:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}
    last_input = str(payload.get("lastUserInput") or "")
    if "[force]" in last_input.lower():
        return {}

    ctx_threshold = int(os.environ.get("HABSTACK_CACHE_CTX", "50000"))
    ttl_sec = int(os.environ.get("HABSTACK_CACHE_TTL", "300"))

    tpath = resolve_transcript_path(payload)
    info = inspect_transcript(tpath)
    ctx = int(info["last_context_tokens"])
    if ctx < ctx_threshold:
        return {}

    now = time.time() if now_ts is None else now_ts
    idle_sec = max(0.0, now - float(info["last_timestamp_epoch"] or now))
    req_model = str(payload.get("modelName") or "").strip()
    last_model = str(info["last_model"] or "").strip()
    model_changed = bool(req_model and req_model != "auto" and last_model and req_model != last_model)
    is_auto_wakeup = (
        info.get("last_record_type") in ("SYSTEM_MESSAGE", "GENERIC")
        and int(info.get("last_seq") or 0) > int(info.get("last_user_seq") or 0)
        and int(info.get("last_seq") or 0) > int(info.get("last_planner_seq") or 0)
    )
    cache_cold = (idle_sec >= ttl_sec) and not is_auto_wakeup

    if not (cache_cold or model_changed):
        return {}

    saved = run_handoff_extract(tpath, payload.get("cwd"))
    handoff_note = "handoff saved" if saved else "no handoff"
    k = ctx // 1000
    if model_changed:
        msg = f"model switch ctx {k}k; {handoff_note} -> new chat (or [force])"
    else:
        mins = int(idle_sec // 60)
        msg = f"cache cold ctx {k}k idle {mins}m; {handoff_note} -> new chat (or [force])"

    return {
        "injectSteps": [{"errorMessage": {"userMessage": msg}}],
        "terminationBehavior": "terminate",
    }
