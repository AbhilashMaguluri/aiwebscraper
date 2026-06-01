from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, TypeVar

from app.core.errors import CircuitBreakerOpenError


T = TypeVar("T")


class CircuitBreaker:
    def __init__(self, failure_threshold: int, recovery_timeout_seconds: int):
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = recovery_timeout_seconds

        self._state = "closed"
        self._failure_count = 0
        self._opened_until = 0.0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> str:
        return self._state

    async def call(self, operation: Callable[..., Awaitable[T]], *args, **kwargs) -> T:
        await self._guard_before_call()
        try:
            result = await operation(*args, **kwargs)
        except Exception:
            await self._on_failure()
            raise
        await self._on_success()
        return result

    async def _guard_before_call(self) -> None:
        async with self._lock:
            if self._state != "open":
                return

            now = time.monotonic()
            if now < self._opened_until:
                raise CircuitBreakerOpenError("Primary LLM circuit is open")

            self._state = "half-open"

    async def _on_failure(self) -> None:
        async with self._lock:
            self._failure_count += 1
            if self._failure_count < self.failure_threshold:
                return

            self._state = "open"
            self._opened_until = time.monotonic() + self.recovery_timeout_seconds

    async def _on_success(self) -> None:
        async with self._lock:
            self._state = "closed"
            self._failure_count = 0
            self._opened_until = 0.0
