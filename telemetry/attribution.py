"""Turn annotation (compaction/cache resets) and tool-output EWU attribution."""

from __future__ import annotations

import sqlite3
import statistics

from telemetry.schema import DEFAULT_WEIGHTS, WeightProfile


def annotate_turns(turns: list[dict]) -> list[dict]:
    """Mark compaction_event and cache_miss_reset flags on ordered turn dicts."""
    prev_context = 0
    prev_compaction = False

    for turn in turns:
        turn_index = int(turn.get("turn_index", 0))
        turn_type = str(turn.get("turn_type", ""))
        context_tokens = int(turn.get("context_tokens", 0))
        cache_read = int(turn.get("cache_read_input", 0))
        uncached = int(turn.get("uncached_input", 0))

        is_checkpoint = turn_type == "checkpoint"
        sharp_drop = (
            not is_checkpoint
            and not prev_compaction
            and prev_context >= 10000
            and context_tokens < prev_context * 0.70
        )
        compaction_event = 1 if (is_checkpoint or sharp_drop) else 0

        cache_miss_reset = (
            1
            if (
                turn_index > 1
                and not prev_compaction
                and not is_checkpoint
                and prev_context >= 5000
                and cache_read == 0
                and uncached > 0
            )
            else 0
        )

        turn["compaction_event"] = compaction_event
        turn["cache_miss_reset"] = cache_miss_reset

        prev_context = context_tokens
        prev_compaction = compaction_event == 1

    return turns


def attribute_tool_calls(
    turns: list[dict],
    tool_calls: list[dict],
    weights: WeightProfile = DEFAULT_WEIGHTS,
) -> list[dict]:
    """Compute realized lifetime and EWU for each tool call given annotated turns."""
    if not turns:
        for tc in tool_calls:
            tc["eviction_turn"] = int(tc.get("turn_index", 0))
            tc["lifetime_turns"] = 0
            tc["cache_miss_recharges"] = 0
            tc["realized_ewu"] = 0.0
        return tool_calls

    max_turn = max(int(t["turn_index"]) for t in turns)
    compaction_turns = sorted(
        int(t["turn_index"]) for t in turns if int(t.get("compaction_event", 0)) == 1
    )
    cache_miss_turns = {
        int(t["turn_index"]) for t in turns if int(t.get("cache_miss_reset", 0)) == 1
    }

    w_initial = float(weights.initial_input)
    w_cr = float(weights.cache_read)

    for tc in tool_calls:
        t0 = int(tc["turn_index"])
        est_tokens = max(0, int(tc.get("est_tokens", 0)))

        # Earliest compaction strictly after injection turn, else session end.
        eviction_turn = next((ct for ct in compaction_turns if ct > t0), max_turn)
        lifetime_turns = max(0, eviction_turn - t0)

        if lifetime_turns == 0 or est_tokens == 0:
            tc["eviction_turn"] = eviction_turn
            tc["lifetime_turns"] = 0
            tc["cache_miss_recharges"] = 0
            tc["realized_ewu"] = 0.0
            continue

        # Output emitted on t0 enters prompt on t0 + 1 (paying w_initial).
        # Subsequent turns t0 + 2 .. eviction_turn pay w_cr (or w_initial on cache miss).
        re_read_turns = range(t0 + 2, eviction_turn + 1)
        cache_miss_recharges = sum(1 for t in re_read_turns if t in cache_miss_turns)
        cached_re_reads = max(0, (lifetime_turns - 1) - cache_miss_recharges)

        realized_ewu = est_tokens * (
            w_initial + w_cr * cached_re_reads + w_initial * cache_miss_recharges
        )

        tc["eviction_turn"] = eviction_turn
        tc["lifetime_turns"] = lifetime_turns
        tc["cache_miss_recharges"] = cache_miss_recharges
        tc["realized_ewu"] = round(realized_ewu, 2)

    return tool_calls


def estimate_remaining_turns(
    conn: sqlite3.Connection,
    current_turn: int,
    default_horizon: int = 10,
) -> tuple[float, str]:
    """Empirical remaining-turns prior E[R | t_now] from completed sessions."""
    rows = conn.execute(
        "SELECT turn_count FROM sessions WHERE is_ongoing = 0 AND turn_count > ?",
        (int(current_turn),),
    ).fetchall()
    if rows:
        remaining = [int(r[0]) - int(current_turn) for r in rows]
        return float(statistics.median(remaining)), f"median_remaining(n={len(rows)})"

    all_rows = conn.execute(
        "SELECT turn_count FROM sessions WHERE is_ongoing = 0 AND turn_count > 0"
    ).fetchall()
    if all_rows:
        med_total = max(1.0, float(statistics.median(int(r[0]) for r in all_rows)))
        return med_total, f"median_session_length(n={len(all_rows)})"

    return float(default_horizon), f"default_horizon(+{default_horizon})"


def compute_projected_tool_ewu(
    est_tokens: int,
    realized_ewu: float,
    remaining_turns: float,
    weights: WeightProfile = DEFAULT_WEIGHTS,
) -> float:
    """Projected EWU for a tool output still live since the last compaction."""
    return round(
        float(realized_ewu) + max(0, est_tokens) * float(weights.cache_read) * max(0.0, remaining_turns),
        2,
    )
