from __future__ import annotations

import asyncio
import time


class FixedWindowRateLimiter:
    """Bounded fixed windows. At capacity, new keys fail closed until a window expires."""

    def __init__(self, limit: int, window: float, clock=time.monotonic, max_buckets: int = 4096):
        self.limit = max(1, limit)
        self.window = max(0.001, window)
        self.clock = clock
        self.max_buckets = max(1, max_buckets)
        self._buckets: dict[str, tuple[float, int]] = {}
        self._lock = asyncio.Lock()

    def _prune(self, now: float) -> None:
        expired = [key for key, (start, _) in self._buckets.items() if now - start >= self.window]
        for key in expired:
            del self._buckets[key]

    async def check(self, key: str) -> tuple[bool, float]:
        async with self._lock:
            now = self.clock()
            if key not in self._buckets and len(self._buckets) >= self.max_buckets:
                self._prune(now)
                if len(self._buckets) >= self.max_buckets:
                    earliest = min(start for start, _ in self._buckets.values())
                    return False, max(0.0, self.window - (now - earliest))
            start, count = self._buckets.get(key, (now, 0))
            if now - start >= self.window:
                start, count = now, 0
            if count >= self.limit:
                return False, max(0.0, self.window - (now - start))
            self._buckets[key] = (start, count + 1)
            return True, max(0.0, self.window - (now - start))
