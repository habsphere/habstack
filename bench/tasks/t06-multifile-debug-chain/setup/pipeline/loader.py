"""Sample event loader."""


def load_events() -> list[dict]:
    return [
        {"id": 1, "status": "ok", "latency_ms": 1200},
        {"id": 2, "status": "err", "latency_ms": 500},
        {"id": 3, "status": "ok", "latency_ms": 1800},
        {"id": 4, "status": "ok", "latency_ms": 2500},
        {"id": 5, "status": "ok", "latency_ms": 1500},
    ]
