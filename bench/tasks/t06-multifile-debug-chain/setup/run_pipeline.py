"""CLI entry point for the mini pipeline."""

from pipeline.loader import load_events
from pipeline.report import build_report
from pipeline.transform import filter_events


def main() -> int:
    events = filter_events(load_events())
    rep = build_report(events)
    print(f"count={rep['count']} total_ms={rep['total_ms']}")
    return 0 if rep["count"] == 3 and rep["total_ms"] == 4500 else 1


if __name__ == "__main__":
    raise SystemExit(main())
