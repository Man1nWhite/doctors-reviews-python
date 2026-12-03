from __future__ import annotations

import asyncio
import time
from collections import OrderedDict


class FixedWindowRateLimiter:
    """Fixed-window limiter with LRU eviction.

    Buckets are kept in access order so that a client flooding new keys cannot evict the
    bucket of a client that is currently being rate limited (a plain dict evicted by
    insertion order, which reset the victim's counter and bypassed the limit).
    """

    def __init__(self, limit: int, window: float, clock=time.monotonic, max_buckets: int = 4096):
        self.limit = max(1, limit)
        self.window = max(0.001, window)
        self.clock = clock
        self.max_buckets = max(1, max_buckets)
        self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self._lock = asyncio.Lock()

    def _prune(self, now: float) -> None:
        expired = [key for key, (start, _) in self._buckets.items() if now - start >= self.window]
        for key in expired:
            self._buckets.pop(key, None)
        while len(self._buckets) > self.max_buckets:
            self._buckets.popitem(last=False)

    async def check(self, key: str) -> tuple[bool, float]:
        async with self._lock:
            now = self.clock()
            start, count = self._buckets.get(key, (now, 0))
            if now - start >= self.window:
                start, count = now, 0
            if count >= self.limit:
                # Keep an active, currently-blocked bucket at the most-recently-used end.
                self._buckets[key] = (start, count)
                self._buckets.move_to_end(key)
                return False, max(0.0, self.window - (now - start))
            self._buckets[key] = (start, count + 1)
            self._buckets.move_to_end(key)
            if len(self._buckets) > self.max_buckets:
                self._prune(now)
            return True, max(0.0, self.window - (now - start))
