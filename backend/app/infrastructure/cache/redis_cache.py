from __future__ import annotations

import asyncio
import time

from app.application.interfaces.cache import CachePort


class InMemoryCache(CachePort):
    def __init__(self):
        self._values: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> str | None:
        now = time.monotonic()
        async with self._lock:
            payload = self._values.get(key)
            if payload is None:
                return None
            value, expires_at = payload
            if expires_at <= now:
                del self._values[key]
                return None
            return value

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        expires_at = time.monotonic() + ttl_seconds
        async with self._lock:
            self._values[key] = (value, expires_at)


class OptionalRedisCache(CachePort):
    def __init__(self, redis_url: str | None):
        self._memory = InMemoryCache()
        self._redis_client = None
        self._available = False

        if redis_url:
            try:
                from redis.asyncio import Redis

                self._redis_client = Redis.from_url(redis_url, decode_responses=True)
                self._available = True
            except Exception:
                self._available = False

    async def get(self, key: str) -> str | None:
        if self._available and self._redis_client is not None:
            try:
                return await self._redis_client.get(key)
            except Exception:
                self._available = False
        return await self._memory.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        if self._available and self._redis_client is not None:
            try:
                await self._redis_client.set(name=key, value=value, ex=ttl_seconds)
                return
            except Exception:
                self._available = False
        await self._memory.set(key, value, ttl_seconds)
