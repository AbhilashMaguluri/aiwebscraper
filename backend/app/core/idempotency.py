from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class IdempotencyRecord:
    fingerprint: str
    status_code: int
    headers: dict[str, str]
    media_type: str | None
    body: bytes
    expires_at: float


class IdempotencyStore:
    def __init__(self, ttl_seconds: int, max_entries: int = 10_000):
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._items: dict[str, IdempotencyRecord] = {}

    def make_storage_key(self, key: str, path: str) -> str:
        return f"{path}:{key}"

    def get(self, key: str, path: str) -> IdempotencyRecord | None:
        storage_key = self.make_storage_key(key, path)
        now = time.monotonic()
        with self._lock:
            record = self._items.get(storage_key)
            if not record:
                return None
            if record.expires_at <= now:
                del self._items[storage_key]
                return None
            return record

    def set(
        self,
        key: str,
        path: str,
        *,
        fingerprint: str,
        status_code: int,
        headers: dict[str, str],
        media_type: str | None,
        body: bytes,
    ) -> None:
        storage_key = self.make_storage_key(key, path)
        now = time.monotonic()
        with self._lock:
            if len(self._items) >= self._max_entries:
                self._evict_expired_or_oldest(now)

            self._items[storage_key] = IdempotencyRecord(
                fingerprint=fingerprint,
                status_code=status_code,
                headers=headers,
                media_type=media_type,
                body=body,
                expires_at=now + self._ttl_seconds,
            )

    def _evict_expired_or_oldest(self, now: float) -> None:
        expired = [key for key, value in self._items.items() if value.expires_at <= now]
        for key in expired:
            del self._items[key]

        if len(self._items) < self._max_entries:
            return

        oldest_key = min(self._items, key=lambda k: self._items[k].expires_at)
        del self._items[oldest_key]
