"""PreInvocation/PostInvocation hook: emit zero-token per-prompt 5h quota % and EWU summary."""

from __future__ import annotations

import os
from typing import Callable

from hooks.agy.common import load_state, resolve_transcript_path, save_state
from telemetry.usage import (
    compute_bucket_delta,
    fetch_agy_usage,
    format_usage_line,
    inspect_prompt_transcript,
    select_bucket_pair,
)


def handle(
    payload: dict,
    usage_fetcher: Callable[[], dict | None] | None = None,
    now_ts: float | None = None,
) -> dict:
    if os.environ.get("HABSTACK_USAGE_METER", "1").strip().lower() in {"0", "false", "off"}:
        return {}

    try:
        timeout = float(os.environ.get("HABSTACK_USAGE_TIMEOUT", "6.0"))
    except ValueError:
        timeout = 6.0
    skip_rpc = os.environ.get("HABSTACK_USAGE_SKIP_RPC", "").strip().lower() in {"1", "true", "yes"}

    def _fetch() -> dict | None:
        if skip_rpc:
            return None
        if usage_fetcher is not None:
            return usage_fetcher()
        return fetch_agy_usage(timeout=timeout)

    event = str(payload.get("hookEventName") or "")
    cid = str(payload.get("conversationId") or "default")
    tpath = resolve_transcript_path(payload)

    if event == "PreInvocation":
        if int(payload.get("invocationNum") or 0) != 0:
            return {}
        info = inspect_prompt_transcript(tpath)
        last_user_step = info["last_user_step"]
        inferred = last_user_step is None
        start_step = last_user_step if not inferred else max(-1, int(payload.get("initialNumSteps") or 0) - 1)

        sp, state = load_state(payload.get("artifactDirectoryPath"), cid)
        um = state.get("usage_meter") or {}
        if um.get("before_captured") and um.get("reported_step") is None:
            if not inferred and um.get("start_step") == start_step:
                return {}
            if not inferred and um.get("start_step_inferred"):
                um["start_step"] = start_step
                um["start_step_inferred"] = False
                state["usage_meter"] = um
                save_state(sp, state)
                return {}

        before_quota = _fetch()
        state["usage_meter"] = {
            "start_step": start_step,
            "start_step_inferred": inferred,
            "before_quota": before_quota,
            "before_captured": True,
            "reported_step": None,
        }
        save_state(sp, state)
        return {}

    if event == "PostInvocation":
        sp, state = load_state(payload.get("artifactDirectoryPath"), cid)
        um = state.get("usage_meter") or {}
        since_step = um.get("start_step")
        info = inspect_prompt_transcript(tpath, since_step=since_step)
        if info["latest_planner_step"] is None or info["prompt_calls"] == 0:
            return {}
        if info["latest_planner_has_tools"]:
            return {}
        if um.get("reported_step") == info["latest_planner_step"]:
            return {}

        after_quota = _fetch()
        b5, bwk, prefix = select_bucket_pair(um.get("before_quota"), after_quota, info["prompt_models"])
        before_q = um.get("before_quota") or {}
        after_q = after_quota or {}
        d5 = compute_bucket_delta(before_q.get(b5), after_q.get(b5))
        dw = compute_bucket_delta(before_q.get(bwk), after_q.get(bwk))
        line = format_usage_line(info, d5, dw, bucket_prefix=prefix, now_ts=now_ts)

        um["reported_step"] = info["latest_planner_step"]
        state["usage_meter"] = um
        save_state(sp, state)
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {"user_markdown": line},
                    }
                }
            ]
        }

    return {}
