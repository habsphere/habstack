"""PreInvocation/PostInvocation hook: emit zero-token per-prompt 5h quota % and EWU summary."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable

from hooks.agy.common import REPO_ROOT, load_state, resolve_transcript_path, save_state
from telemetry.usage import (
    compute_bucket_delta,
    fetch_agy_usage,
    format_usage_line,
    inspect_prompt_transcript,
    is_quota_pending,
    select_bucket_pair,
)


def _compact_prompt_info(info: dict) -> dict:
    return {
        "prompt_ewu": info.get("prompt_ewu", 0.0),
        "prompt_calls": info.get("prompt_calls", 0),
        "last_context_tokens": info.get("last_context_tokens", 0),
        "prompt_models": list(info.get("prompt_models") or []),
    }


def _settled_snapshot(
    prompt_info: dict,
    before_q: dict,
    after_q: dict,
    pending: bool,
    now_ts: float | None = None,
) -> tuple[dict, str]:
    models = prompt_info.get("prompt_models") or []
    b5, bwk, prefix = select_bucket_pair(before_q or None, after_q or None, models)
    d5 = compute_bucket_delta(before_q.get(b5), after_q.get(b5))
    dw = compute_bucket_delta(before_q.get(bwk), after_q.get(bwk))
    line = format_usage_line(prompt_info, d5, dw, bucket_prefix=prefix, pending=pending, now_ts=now_ts)
    fields = {
        "last_line": line,
        "last_prompt_info": _compact_prompt_info(prompt_info),
        "last_before_quota": before_q,
        "last_after_quota": after_q,
        "last_bucket_prefix": prefix,
        "last_settled": not pending,
    }
    return fields, line


def _read_state_file(sp: Path) -> dict | None:
    if not sp.is_file():
        return None
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _spawn_settle_worker(sp: Path, target_step: int, timeout: float = 6.0) -> None:
    cmd = [
        sys.executable,
        "-m",
        "hooks.agy.usage_meter",
        "--settle",
        str(sp),
        "--step",
        str(target_step),
        "--timeout",
        str(timeout),
    ]
    try:
        subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except OSError:
        pass


def settle_state_file(
    sp: Path,
    target_step: int,
    delays: tuple[float, ...] = (4.0, 8.0, 15.0),
    usage_fetcher: Callable[[], dict | None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    timeout: float = 6.0,
    now_ts: float | None = None,
) -> bool:
    """Poll quota in the background to replace a pending 0.00% delta once backend settles."""
    for delay in delays:
        sleep_fn(delay)
        state = _read_state_file(sp)
        if state is None:
            return False
        um = state.get("usage_meter")
        if not isinstance(um, dict):
            return False
        if um.get("last_reported_step") != target_step or um.get("last_settled") is True:
            return False

        after_quota = usage_fetcher() if usage_fetcher is not None else fetch_agy_usage(timeout=timeout)
        if not after_quota:
            continue

        prompt_info = um.get("last_prompt_info")
        before_q = um.get("last_before_quota")
        if not isinstance(prompt_info, dict) or not isinstance(before_q, dict):
            return False

        models = prompt_info.get("prompt_models") or []
        b5, bwk, prefix = select_bucket_pair(before_q or None, after_quota, models)
        d5 = compute_bucket_delta(before_q.get(b5), after_quota.get(b5))
        dw = compute_bucket_delta(before_q.get(bwk), after_quota.get(bwk))
        if not is_quota_pending(prompt_info, d5, dw):
            fresh = _read_state_file(sp)
            if fresh is None:
                return False
            fresh_um = fresh.get("usage_meter")
            if not isinstance(fresh_um, dict):
                return False
            if fresh_um.get("last_reported_step") != target_step or fresh_um.get("last_settled") is True:
                return False
            line = format_usage_line(prompt_info, d5, dw, bucket_prefix=prefix, pending=False, now_ts=now_ts)
            fresh_um["last_after_quota"] = after_quota
            fresh_um["last_bucket_prefix"] = prefix
            fresh_um["last_settled"] = True
            fresh_um["last_line"] = line
            fresh["usage_meter"] = fresh_um
            save_state(sp, fresh)
            return True

    fresh = _read_state_file(sp)
    if fresh is not None:
        fresh_um = fresh.get("usage_meter")
        if (
            isinstance(fresh_um, dict)
            and fresh_um.get("last_reported_step") == target_step
            and not fresh_um.get("last_settled")
        ):
            prompt_info = fresh_um.get("last_prompt_info")
            before_q = fresh_um.get("last_before_quota") or {}
            after_q = fresh_um.get("last_after_quota") or {}
            if isinstance(prompt_info, dict) and after_q:
                fields, _ = _settled_snapshot(prompt_info, before_q, after_q, pending=False, now_ts=now_ts)
                fresh_um.update(fields)
            else:
                fresh_um["last_settled"] = True
            fresh["usage_meter"] = fresh_um
            save_state(sp, fresh)
    return False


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
        carried = {
            "last_line": um.get("last_line"),
            "last_prompt_info": um.get("last_prompt_info"),
            "last_before_quota": um.get("last_before_quota"),
            "last_after_quota": um.get("last_after_quota"),
            "last_bucket_prefix": um.get("last_bucket_prefix"),
            "last_settled": um.get("last_settled"),
            "last_reported_step": um.get("last_reported_step"),
        }
        prev_info = um.get("last_prompt_info")
        prev_before = um.get("last_before_quota")
        if (
            um.get("last_settled") is False
            and isinstance(prev_info, dict)
            and isinstance(prev_before, dict)
            and before_quota
        ):
            models = prev_info.get("prompt_models") or []
            b5, bwk, prefix = select_bucket_pair(prev_before or None, before_quota, models)
            d5 = compute_bucket_delta(prev_before.get(b5), before_quota.get(b5))
            dw = compute_bucket_delta(prev_before.get(bwk), before_quota.get(bwk))
            if not is_quota_pending(prev_info, d5, dw):
                fields, _ = _settled_snapshot(prev_info, prev_before, before_quota, pending=False, now_ts=now_ts)
                carried.update(fields)

        state["usage_meter"] = {
            "start_step": start_step,
            "start_step_inferred": inferred,
            "before_quota": before_quota,
            "before_captured": True,
            "reported_step": None,
            **carried,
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
        pending = is_quota_pending(info, d5, dw)
        line = format_usage_line(info, d5, dw, bucket_prefix=prefix, pending=pending, now_ts=now_ts)

        target_step = info["latest_planner_step"]
        um["reported_step"] = target_step
        um["last_reported_step"] = target_step
        um["last_line"] = line
        um["last_prompt_info"] = _compact_prompt_info(info)
        um["last_before_quota"] = before_q
        um["last_after_quota"] = after_q
        um["last_bucket_prefix"] = prefix
        um["last_settled"] = not pending
        state["usage_meter"] = um
        save_state(sp, state)

        bg_enabled = os.environ.get("HABSTACK_USAGE_BG_SETTLE", "1").strip().lower() not in {"0", "false", "off"}
        if pending and not skip_rpc and usage_fetcher is None and bg_enabled:
            _spawn_settle_worker(sp, int(target_step), timeout=timeout)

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


def main() -> int:
    parser = argparse.ArgumentParser(description="Background quota settlement helper for usage_meter.")
    parser.add_argument("--settle", type=Path, required=True, help="Path to hook state JSON file.")
    parser.add_argument("--step", type=int, required=True, help="Target planner step index to settle.")
    parser.add_argument("--timeout", type=float, default=6.0, help="RPC timeout in seconds.")
    args = parser.parse_args()
    settle_state_file(args.settle, args.step, timeout=args.timeout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
