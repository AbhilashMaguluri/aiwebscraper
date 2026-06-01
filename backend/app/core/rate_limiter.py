from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    last_refill: float


class TokenBucketLimiter:
    def __init__(self, requests_per_minute: int):
        if requests_per_minute <= 0:
            raise ValueError("requests_per_minute must be positive")

        self.capacity = float(requests_per_minute)
        self.refill_rate = self.capacity / 60.0
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        self._last_gc = time.monotonic()

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            self._garbage_collect(now)

            bucket = self._buckets.get(key)
            if bucket is None:
                self._buckets[key] = _Bucket(tokens=self.capacity - 1.0, last_refill=now)
                return True, 0

            elapsed = max(0.0, now - bucket.last_refill)
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self.refill_rate)
            bucket.last_refill = now

            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True, 0

            missing_tokens = 1.0 - bucket.tokens
            retry_after = max(1, int(missing_tokens / self.refill_rate))
            return False, retry_after

    def _garbage_collect(self, now: float) -> None:
        if now - self._last_gc < 300:
            return

        stale_cutoff = now - 600
        stale_keys = [
            key for key, bucket in self._buckets.items() if bucket.last_refill < stale_cutoff
        ]
        for key in stale_keys:
            del self._buckets[key]
        self._last_gc = now
