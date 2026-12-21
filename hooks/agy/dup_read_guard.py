"""PreToolUse hook (read_file): deny redundant same-epoch reads of unchanged file ranges."""

from __future__ import annotations

from pathlib import Path

from hooks.agy.common import inspect_transcript, load_state, resolve_transcript_path, save_state


def handle(payload: dict) -> dict:
    tc = payload.get("toolCall") or {}
    if tc.get("name") != "read_file":
        return {"decision": "allow"}
    args = tc.get("args") or {}
    raw_path = args.get("Path")
    if not raw_path:
        return {"decision": "allow"}

    target = Path(str(raw_path))
    if not target.is_file():
        return {"decision": "allow"}

    try:
        resolved = str(target.resolve())
        mtime = round(target.stat().st_mtime, 3)
    except OSError:
        return {"decision": "allow"}

    start = int(args.get("StartLine") or 1)
    end = int(args.get("EndLine") or 10**9)
    step_idx = int(payload.get("stepIdx") or 0)

    tpath = resolve_transcript_path(payload)
    epoch = str(inspect_transcript(tpath)["last_compaction_step"])

    cid = str(payload.get("conversationId") or "default")
    sp, state = load_state(payload.get("artifactDirectoryPath"), cid)
    reads = state.get("reads") or {}
    if reads.get("epoch") != epoch:
        reads = {"epoch": epoch, "entries": {}}
        state["reads"] = reads

    entries = reads.setdefault("entries", {})
    file_reads = entries.get(resolved) or []
    for rec in file_reads:
        if rec.get("mtime") == mtime and int(rec.get("start", 1)) <= start and int(rec.get("end", 10**9)) >= end:
            return {
                "decision": "deny",
                "reason": f"dup read {target.name} unchanged (step {rec.get('step', '?')})",
            }

    file_reads.append({"mtime": mtime, "start": start, "end": end, "step": step_idx})
    entries[resolved] = file_reads[-10:]
    save_state(sp, state)
    return {"decision": "allow"}
