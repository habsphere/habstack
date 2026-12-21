"""PreInvocation hook: debounced 60k warn (user-only, 0 tokens) and 100k auto-handoff cap."""

from __future__ import annotations

import os

from hooks.agy.common import (
    inspect_transcript,
    load_state,
    resolve_transcript_path,
    run_handoff_extract,
    save_state,
)


def handle(payload: dict) -> dict:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}

    warn_ctx = int(os.environ.get("HABSTACK_DRIFT_WARN", "60000"))
    cap_ctx = int(os.environ.get("HABSTACK_DRIFT_CAP", "100000"))

    tpath = resolve_transcript_path(payload)
    info = inspect_transcript(tpath)
    ctx = int(info["last_context_tokens"])
    if ctx < warn_ctx:
        return {}

    cid = str(payload.get("conversationId") or "default")
    epoch = str(info["last_compaction_step"])
    sp, state = load_state(payload.get("artifactDirectoryPath"), cid)
    drift = state.setdefault("drift", {})
    if drift.get("epoch") != epoch:
        drift = {"epoch": epoch, "warned_60k": False, "capped_100k": False}
        state["drift"] = drift

    k = ctx // 1000
    if ctx >= cap_ctx and not drift.get("capped_100k"):
        drift["capped_100k"] = True
        drift["warned_60k"] = True
        save_state(sp, state)
        saved = run_handoff_extract(tpath, payload.get("cwd"))
        note = "handoff saved" if saved else "no handoff"
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "ctx 100k cap; finish turn, stop",
                        "metadata": {"user_markdown": f"ctx {k}k cap; {note} -> new chat"},
                    }
                }
            ]
        }

    if ctx >= warn_ctx and not drift.get("warned_60k"):
        drift["warned_60k"] = True
        save_state(sp, state)
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {"user_markdown": f"ctx {k}k warn; wrap or handoff"},
                    }
                }
            ]
        }

    return {}
