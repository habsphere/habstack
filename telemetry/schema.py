"""SQLite schema and EWU weight profiles for habstack telemetry."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "telemetry" / "ledger.sqlite"


@dataclass(frozen=True)
class WeightProfile:
    cache_write: float = 1.25
    cache_read: float = 0.1
    output: float = 5.0
    initial_input: float = 1.0


DEFAULT_WEIGHTS = WeightProfile()

HARNESS_WEIGHTS: dict[str, WeightProfile] = {
    "agy": WeightProfile(cache_write=1.25, cache_read=0.1, output=5.0, initial_input=1.0),
    "claude": WeightProfile(cache_write=1.25, cache_read=0.1, output=5.0, initial_input=1.25),
    "mcode": WeightProfile(cache_write=1.25, cache_read=0.1, output=5.0, initial_input=1.0),
}


def compute_ewu(
    uncached_input: int,
    cache_write_input: int,
    cache_read_input: int,
    visible_output: int,
    thinking_output: int = 0,
    weights: WeightProfile = DEFAULT_WEIGHTS,
) -> float:
    return (
        float(uncached_input)
        + weights.cache_write * float(cache_write_input)
        + weights.cache_read * float(cache_read_input)
        + weights.output * float(visible_output + thinking_output)
    )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    harness TEXT NOT NULL,
    title TEXT,
    workspace TEXT,
    parent_session_id TEXT,
    nesting_depth INTEGER DEFAULT 0,
    primary_model TEXT,
    started_at TEXT,
    ended_at TEXT,
    is_ongoing INTEGER DEFAULT 0,
    turn_count INTEGER DEFAULT 0,
    compaction_count INTEGER DEFAULT 0,
    cache_bust_count INTEGER DEFAULT 0,
    peak_context_tokens INTEGER DEFAULT 0,
    total_uncached_input INTEGER DEFAULT 0,
    total_cache_write_input INTEGER DEFAULT 0,
    total_cache_read_input INTEGER DEFAULT 0,
    total_visible_output INTEGER DEFAULT 0,
    total_thinking_output INTEGER DEFAULT 0,
    total_ewu REAL DEFAULT 0.0,
    cache_hit_rate REAL DEFAULT 0.0,
    source_path TEXT,
    source_mtime REAL
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    turn_index INTEGER NOT NULL,
    step_index INTEGER,
    turn_type TEXT NOT NULL,
    model TEXT,
    timestamp TEXT,
    uncached_input INTEGER NOT NULL DEFAULT 0,
    cache_write_input INTEGER NOT NULL DEFAULT 0,
    cache_read_input INTEGER NOT NULL DEFAULT 0,
    visible_output INTEGER NOT NULL DEFAULT 0,
    thinking_output INTEGER NOT NULL DEFAULT 0,
    thinking_chars INTEGER NOT NULL DEFAULT 0,
    content_chars INTEGER NOT NULL DEFAULT 0,
    context_tokens INTEGER NOT NULL DEFAULT 0,
    compaction_event INTEGER NOT NULL DEFAULT 0,
    cache_miss_reset INTEGER NOT NULL DEFAULT 0,
    ewu REAL NOT NULL DEFAULT 0.0,
    UNIQUE(session_id, turn_index)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    turn_index INTEGER NOT NULL,
    step_index INTEGER,
    tool_name TEXT NOT NULL,
    command_summary TEXT,
    status TEXT,
    exit_code INTEGER,
    tool_bytes INTEGER NOT NULL DEFAULT 0,
    tool_arg_bytes INTEGER NOT NULL DEFAULT 0,
    est_tokens INTEGER NOT NULL DEFAULT 0,
    eviction_turn INTEGER NOT NULL DEFAULT 0,
    lifetime_turns INTEGER NOT NULL DEFAULT 0,
    cache_miss_recharges INTEGER NOT NULL DEFAULT 0,
    realized_ewu REAL NOT NULL DEFAULT 0.0,
    timestamp TEXT
);

CREATE INDEX IF NOT EXISTS idx_turns_session_turn ON turns(session_id, turn_index);
CREATE INDEX IF NOT EXISTS idx_tool_calls_session_turn ON tool_calls(session_id, turn_index);
CREATE INDEX IF NOT EXISTS idx_tool_calls_name ON tool_calls(tool_name);
CREATE INDEX IF NOT EXISTS idx_sessions_harness_started ON sessions(harness, started_at);
"""


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_SQL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tool_calls)").fetchall()}
    if "tool_arg_bytes" not in cols:
        conn.execute("ALTER TABLE tool_calls ADD COLUMN tool_arg_bytes INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn
