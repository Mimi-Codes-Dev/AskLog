from __future__ import annotations

import threading
import time
from collections import deque


class LoginRateLimiter:
    def __init__(self, max_attempts: int, window_seconds: int) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, values: deque[float], now: float) -> None:
        threshold = now - self.window_seconds
        while values and values[0] <= threshold:
            values.popleft()

    def is_limited(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            values = self._attempts.get(key)
            if values is None:
                return False
            self._prune(values, now)
            if not values:
                self._attempts.pop(key, None)
                return False
            return len(values) >= self.max_attempts

    def add_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            values = self._attempts.setdefault(key, deque())
            self._prune(values, now)
            values.append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)
