"""Minimal cache stub to extend with TTL expiry and max_size eviction."""

import time
from typing import Callable


class TTLCache:
    def __init__(self, ttl_s: float = 60.0, max_size: int = 128, clock: Callable[[], float] = time.monotonic):
        self.ttl_s = ttl_s
        self.max_size = max_size
        self.clock = clock
        self._data: dict = {}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value) -> None:
        self._data[key] = value

    def __len__(self) -> int:
        return len(self._data)
