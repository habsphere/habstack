"""PreInvocation hook: drag-gated drift warn and silent handoff snapshot (0 LLM tokens, non-blocking).

No fixed raw-context ceiling: short high-context bursts (e.g. 250k over 10 turns) pass untouched.
Triggers only on sustained drag:
- Warn: ctx >= 80k AND epoch_turns >= 20
- Snapshot: (ctx >= 80k AND epoch_turns >= 35) OR epoch_cache_read_ewu >= 1.5M
"""

from __future__ import annotations

import os

from hooks.agy.common import (
    inspect_transcript,
    load_state,
    resolve_transcript_path,
    run_handoff_extract,
    save_state,
)


def _fmt_ewu(val: float) -> str:
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    return f"{int(val // 1000)}k"


def handle(payload: dict) -> dict:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}

    warn_ctx = int(os.environ.get("HABSTACK_DRIFT_WARN_CTX") or os.environ.get("HABSTACK_DRIFT_WARN") or "80000")
    warn_turns = int(os.environ.get("HABSTACK_DRIFT_WARN_TURNS", "20"))
    snap_ctx = int(os.environ.get("HABSTACK_DRIFT_SNAP_CTX") or os.environ.get("HABSTACK_DRIFT_CAP") or "80000")
    snap_turns = int(os.environ.get("HABSTACK_DRIFT_SNAP_TURNS", "35"))
    drag_ewu_cap = float(os.environ.get("HABSTACK_DRIFT_DRAG_EWU", "1500000"))

    tpath = resolve_transcript_path(payload)
    info = inspect_transcript(tpath)
    ctx = int(info["last_context_tokens"])
    turns = int(info.get("epoch_turns") or 0)
    drag_ewu = float(info.get("epoch_cache_read_ewu") or 0.0)

    snap_due = (ctx >= snap_ctx and turns >= snap_turns) or (drag_ewu >= drag_ewu_cap)
    warn_due = ctx >= warn_ctx and turns >= warn_turns
    if not (snap_due or warn_due):
        return {}

    cid = str(payload.get("conversationId") or "default")
    epoch = str(info["last_compaction_step"])
    sp, state = load_state(payload.get("artifactDirectoryPath"), cid)
    drift = state.setdefault("drift", {})
    if drift.get("epoch") != epoch:
        drift = {"epoch": epoch, "warned": False, "snapshotted": False}
        state["drift"] = drift

    k = ctx // 1000
    if snap_due and not drift.get("snapshotted"):
        drift["snapshotted"] = True
        drift["warned"] = True
        save_state(sp, state)
        saved = run_handoff_extract(tpath, payload.get("cwd"))
        note = "handoff saved" if saved else "no handoff"
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {
                            "user_markdown": (
                                f"ctx {k}k / {turns}t (drag {_fmt_ewu(drag_ewu)} EWU); "
                                f"{note} -> reset at task boundary"
                            )
                        },
                    }
                }
            ]
        }

    if warn_due and not drift.get("warned"):
        drift["warned"] = True
        save_state(sp, state)
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {
                            "user_markdown": f"ctx {k}k / {turns}t warn; wrap or handoff at task boundary"
                        },
                    }
                }
            ]
        }

    return {}
