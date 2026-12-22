"""Filter events using pipeline config."""

from pipeline.config import ACTIVE_STATUS, MAX_LATENCY_MS


def filter_events(events: list[dict]) -> list[dict]:
    return [
        ev
        for ev in events
        if ev.get("status") == ACTIVE_STATUS and ev.get("latency_ms", 0) <= MAX_LATENCY_MS
    ]
