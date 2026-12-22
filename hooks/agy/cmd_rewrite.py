"""PreToolUse hook (run_command): transparently rewrite noisy test/diff commands
to deterministic h-test / h-diff wrappers via agy overwrite.CommandLine.
"""

from __future__ import annotations

import re

from hooks.agy.common import UTILS_DIR

_UNSAFE_SHELL_RE = re.compile(r"(\|\||;|\||>|<\(|`\s*|\$\()")
_STDERR_MERGE_RE = re.compile(r"\s+2>&1\s*$")
_ALREADY_WRAPPED_RE = re.compile(r"(?:^|/)\bh-(?:test|diff|trim|outline|brief|handoff)\b")
_TEST_CMD_RE = re.compile(
    r"^(?:(?:python3?|py)\s+-m\s+(?:pytest|unittest)\b|pytest\b|cargo\s+test\b|go\s+test\b|npm\s+test\b|pnpm\s+test\b|yarn\s+test\b)"
)
_DIFF_CMD_RE = re.compile(r"^git\s+diff(?:\s+(?!.*--stat\b)(?!.*--name-only\b).*)?$")
_STATUS_CMD_RE = re.compile(r"^git\s+status(?:\s+|$)")
_STATUS_COMPACT_FLAG_RE = re.compile(r"(?:^|\s)(?:-s|--short|--porcelain|-u\b|--long\b)")
_LOG_CMD_RE = re.compile(r"^git\s+log(?:\s+|$)")
_LOG_BOUNDED_FLAG_RE = re.compile(r"(?:^|\s)(?:-n\b|--max-count\b|--oneline\b|--pretty\b|--format\b|--stat\b|-\d+\b)")


def _rewrite_segment(segment: str) -> str | None:
    s = segment.strip()
    if not s or _ALREADY_WRAPPED_RE.search(s):
        return None
    s_no_merge = _STDERR_MERGE_RE.sub("", s).strip()
    if _TEST_CMD_RE.match(s_no_merge):
        h_test = UTILS_DIR / "h-test"
        if h_test.is_file():
            return f"{h_test} -- {s_no_merge}"
    if _DIFF_CMD_RE.match(s_no_merge):
        h_diff = UTILS_DIR / "h-diff"
        if h_diff.is_file():
            rest = s_no_merge[len("git diff") :].strip()
            return f"{h_diff} {rest}".strip()
    if _STATUS_CMD_RE.match(s) and not _STATUS_COMPACT_FLAG_RE.search(s):
        return f"{s} -s"
    if _LOG_CMD_RE.match(s) and not _LOG_BOUNDED_FLAG_RE.search(s):
        return f"{s} -n 10 --oneline"
    return None


def rewrite_command(cmd_line: str) -> str | None:
    """Return rewritten command string if safe and beneficial, else None."""
    stripped = (cmd_line or "").strip()
    if not stripped or "\n" in stripped:
        return None
    # Allow harmless trailing 2>&1 (h-test/h-diff merge stderr), but block other redirections/pipes.
    if _UNSAFE_SHELL_RE.search(_STDERR_MERGE_RE.sub("", stripped)):
        return None
    if "&&" in stripped:
        parts = stripped.split("&&")
        changed = False
        out_parts: list[str] = []
        for part in parts:
            rw = _rewrite_segment(part)
            if rw:
                out_parts.append(rw)
                changed = True
            else:
                out_parts.append(part.strip())
        return " && ".join(out_parts) if changed else None
    return _rewrite_segment(stripped)


def handle(payload: dict) -> dict:
    tc = payload.get("toolCall") or {}
    if tc.get("name") != "run_command":
        return {"decision": "allow"}
    args = tc.get("args") or {}
    cmd_line = args.get("CommandLine")
    if not isinstance(cmd_line, str):
        return {"decision": "allow"}
    rewritten = rewrite_command(cmd_line)
    if not rewritten:
        return {"decision": "allow"}
    return {
        "decision": "allow",
        "overwrite": {"CommandLine": rewritten},
    }
