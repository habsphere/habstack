"""Summarize filtered events."""


def build_report(events: list[dict]) -> dict:
    total_ms = sum(ev.get("latency_ms", 0) for ev in events)
    return {"count": len(events), "total_ms": total_ms}
