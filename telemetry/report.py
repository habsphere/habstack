"""CLI telemetry report generator for habstack ledger.sqlite."""

from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3

from telemetry.schema import DEFAULT_DB_PATH, init_db


def _fmt_int(n: int | float) -> str:
    return f"{int(round(n)):,}"


def _fmt_ewu(x: float) -> str:
    if x >= 1_000_000:
        return f"{x / 1_000_000:.2f}M"
    if x >= 1_000:
        return f"{x / 1_000:.1f}k"
    return f"{x:.1f}"


def _short_label(title: str | None, workspace: str | None, width: int = 34) -> str:
    raw = (title or "").strip()
    if not raw and workspace:
        raw = workspace.strip("[]\"'").split(",")[-1].rsplit("/", 1)[-1]
    if not raw:
        raw = "(untitled)"
    return raw[:width]


def render_report(conn: sqlite3.Connection, top: int = 10) -> str:
    lines: list[str] = []

    ov = conn.execute(
        """
        SELECT
            COUNT(*) AS sessions,
            SUM(CASE WHEN COALESCE(parent_session_id, '') = '' AND nesting_depth = 0 THEN 1 ELSE 0 END) AS root_sessions,
            SUM(CASE WHEN COALESCE(parent_session_id, '') != '' OR nesting_depth > 0 THEN 1 ELSE 0 END) AS sub_sessions,
            SUM(is_ongoing) AS ongoing,
            COALESCE(SUM(turn_count), 0) AS turns,
            COALESCE(SUM(compaction_count), 0) AS compactions,
            COALESCE(SUM(cache_bust_count), 0) AS cache_busts,
            COALESCE(SUM(total_uncached_input), 0) AS uncached,
            COALESCE(SUM(total_cache_read_input), 0) AS cache_read,
            COALESCE(SUM(total_visible_output + total_thinking_output), 0) AS output_tok,
            COALESCE(SUM(total_ewu), 0.0) AS total_ewu,
            COALESCE(MAX(peak_context_tokens), 0) AS max_ctx
        FROM sessions
        """
    ).fetchone()

    total_ewu = float(ov["total_ewu"] or 0.0)
    uncached = int(ov["uncached"] or 0)
    cache_read = int(ov["cache_read"] or 0)
    cache_hit_pct = (100.0 * cache_read / (uncached + cache_read)) if (uncached + cache_read) > 0 else 0.0

    lines.append("=== HABSTACK TELEMETRY REPORT ===")
    lines.append(
        f"Sessions: {ov['sessions']} (root={ov['root_sessions']}, subagent={ov['sub_sessions']}, ongoing={ov['ongoing']}) | "
        f"Turns: {_fmt_int(ov['turns'])} | Compactions: {ov['compactions']} | Cache-bust resets: {ov['cache_busts']}"
    )
    lines.append(
        f"Tokens:   uncached={_fmt_int(uncached)} | cache_read={_fmt_int(cache_read)} ({cache_hit_pct:.1f}% hit) | "
        f"output={_fmt_int(ov['output_tok'])} | peak_ctx={_fmt_int(ov['max_ctx'])}"
    )
    lines.append(f"Total EWU: {_fmt_ewu(total_ewu)} ({total_ewu:,.1f})")

    # EWU component split
    output_ewu = float(ov["output_tok"] or 0) * 5.0
    cr_ewu = float(cache_read) * 0.1
    lines.append(
        f"EWU split: uncached={_fmt_ewu(uncached)} ({100*uncached/total_ewu if total_ewu else 0:.1f}%) | "
        f"cache_read={_fmt_ewu(cr_ewu)} ({100*cr_ewu/total_ewu if total_ewu else 0:.1f}%) | "
        f"output(5x)={_fmt_ewu(output_ewu)} ({100*output_ewu/total_ewu if total_ewu else 0:.1f}%)"
    )

    # Context-Size / Session Drift Buckets
    lines.append("\n--- Context-Size / Session Drift Buckets ---")
    total_turns = int(ov["turns"] or 0)
    buckets = [
        ("<20k", 0, 20000),
        ("20k-50k", 20000, 50000),
        ("50k-100k", 50000, 100000),
        ("100k-200k", 100000, 200000),
        ("200k+", 200000, 10**9),
    ]
    lines.append(f"{'Bucket':<12} {'Turns':>7} {'%Turns':>7} {'EWU':>10} {'%EWU':>7}")
    for label, lo, hi in buckets:
        r = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(ewu), 0.0) AS e FROM turns WHERE context_tokens >= ? AND context_tokens < ?",
            (lo, hi),
        ).fetchone()
        n = int(r["n"] or 0)
        e = float(r["e"] or 0.0)
        pt = 100.0 * n / total_turns if total_turns else 0.0
        pe = 100.0 * e / total_ewu if total_ewu else 0.0
        lines.append(f"{label:<12} {n:>7} {pt:>6.1f}% {_fmt_ewu(e):>10} {pe:>6.1f}%")

    # Cold-Start Tax (turns 1-3 of root sessions)
    lines.append("\n--- Cold-Start Tax (Turns 1-3 of Root Sessions) ---")
    cs = conn.execute(
        """
        SELECT
            COUNT(DISTINCT s.session_id) AS n_sessions,
            COALESCE(SUM(t.ewu), 0.0) AS cs_ewu,
            COALESCE(AVG(s.turn_count), 0.0) AS avg_turns
        FROM sessions s
        LEFT JOIN turns t ON t.session_id = s.session_id AND t.turn_index <= 3
        WHERE COALESCE(s.parent_session_id, '') = '' AND s.nesting_depth = 0
        """
    ).fetchone()
    n_cs = int(cs["n_sessions"] or 0)
    cs_ewu = float(cs["cs_ewu"] or 0.0)
    avg_cs = cs_ewu / n_cs if n_cs else 0.0
    avg_sess_turns = conn.execute(
        "SELECT COALESCE(AVG(turn_count), 0.0) FROM sessions WHERE COALESCE(parent_session_id, '') = '' AND nesting_depth = 0"
    ).fetchone()[0]
    lines.append(
        f"Root sessions: {n_cs} | Avg session turns: {avg_sess_turns:.1f} | "
        f"Total turns 1-3 EWU: {_fmt_ewu(cs_ewu)} ({100*cs_ewu/total_ewu if total_ewu else 0:.1f}% of total) | "
        f"Avg/session: {_fmt_ewu(avg_cs)}"
    )
    cs_tools = conn.execute(
        """
        SELECT tc.tool_name, COUNT(*) AS cnt
        FROM tool_calls tc
        JOIN sessions s ON s.session_id = tc.session_id
        WHERE COALESCE(s.parent_session_id, '') = '' AND s.nesting_depth = 0 AND tc.turn_index <= 3
        GROUP BY tc.tool_name
        ORDER BY cnt DESC
        LIMIT 6
        """
    ).fetchall()
    if cs_tools:
        top_cs = ", ".join(f"{r['tool_name']}({r['cnt']})" for r in cs_tools)
        lines.append(f"Top cold-start tools: {top_cs}")

    # Model Breakdown
    lines.append("\n--- Model Breakdown ---")
    lines.append(f"{'Model':<28} {'Turns':>6} {'Output':>10} {'AvgCtx':>9} {'EWU':>10} {'%EWU':>7}")
    models = conn.execute(
        """
        SELECT
            COALESCE(model, '(none/checkpoint)') AS m,
            COUNT(*) AS n,
            SUM(visible_output + thinking_output) AS out_tok,
            AVG(context_tokens) AS avg_ctx,
            SUM(ewu) AS e
        FROM turns
        GROUP BY m
        ORDER BY e DESC
        """
    ).fetchall()
    for r in models:
        e = float(r["e"] or 0.0)
        pe = 100.0 * e / total_ewu if total_ewu else 0.0
        lines.append(
            f"{str(r['m'])[:28]:<28} {r['n']:>6} {_fmt_int(r['out_tok']):>10} "
            f"{_fmt_int(r['avg_ctx']):>9} {_fmt_ewu(e):>10} {pe:>6.1f}%"
        )

    # Top Sessions by EWU
    lines.append(f"\n--- Top {top} Sessions by EWU ---")
    lines.append(f"{'ID':<9} {'Title/Workspace':<34} {'Turns':>5} {'PeakCtx':>8} {'Cmp':>3} {'Hit%':>6} {'EWU':>9} {'State':<7}")
    sessions = conn.execute(
        "SELECT * FROM sessions ORDER BY total_ewu DESC LIMIT ?",
        (top,),
    ).fetchall()
    for s in sessions:
        state = "LIVE" if s["is_ongoing"] else "done"
        lines.append(
            f"{s['session_id'][:8]:<9} {_short_label(s['title'], s['workspace']):<34} "
            f"{s['turn_count']:>5} {_fmt_ewu(s['peak_context_tokens']):>8} {s['compaction_count']:>3} "
            f"{s['cache_hit_rate']*100:>5.1f}% {_fmt_ewu(s['total_ewu']):>9} {state:<7}"
        )

    # Top Tool-Call Waste (by Realized EWU)
    lines.append("\n--- Top 10 Tool Types (by Realized EWU) ---")
    total_tool_ewu = float(
        conn.execute("SELECT COALESCE(SUM(realized_ewu), 0.0) FROM tool_calls").fetchone()[0]
    )
    lines.append(f"{'Tool':<20} {'Calls':>6} {'TotalKB':>9} {'AvgB':>7} {'AvgLife':>8} {'RealEWU':>10} {'%Tool':>7}")
    tools = conn.execute(
        """
        SELECT
            tool_name,
            COUNT(*) AS calls,
            SUM(tool_bytes) AS total_b,
            AVG(tool_bytes) AS avg_b,
            AVG(lifetime_turns) AS avg_life,
            SUM(realized_ewu) AS rewu
        FROM tool_calls
        GROUP BY tool_name
        ORDER BY rewu DESC
        LIMIT 10
        """
    ).fetchall()
    for r in tools:
        rewu = float(r["rewu"] or 0.0)
        pt = 100.0 * rewu / total_tool_ewu if total_tool_ewu else 0.0
        lines.append(
            f"{str(r['tool_name'])[:20]:<20} {r['calls']:>6} {r['total_b']/1024.0:>9.1f} "
            f"{r['avg_b']:>7.0f} {r['avg_life']:>8.1f} {_fmt_ewu(rewu):>10} {pt:>6.1f}%"
        )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Print habstack telemetry report.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--ingest-agy", action="store_true", help="Ingest agy logs first.")
    parser.add_argument("--top", type=int, default=10)
    args = parser.parse_args()

    if args.ingest_agy:
        from telemetry.parsers.agy_log import ingest

        stats = ingest(db_path=args.db)
        print(
            f"[ingest] ingested={stats['ingested']} skipped={stats['skipped']} "
            f"turns={stats['total_turns']} tool_calls={stats['total_tool_calls']}\n"
        )

    conn = init_db(args.db)
    print(render_report(conn, top=args.top))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
