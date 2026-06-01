from __future__ import annotations

import asyncio
import logging

from app.application.interfaces.llm import LLMPort
from app.core.circuit_breaker import CircuitBreaker
from app.core.errors import ServiceUnavailableError


logger = logging.getLogger(__name__)


class FailoverLLMRouter(LLMPort):
    def __init__(
        self,
        *,
        primary,
        fallback,
        circuit_breaker: CircuitBreaker,
        max_retries: int,
    ):
        self._primary = primary
        self._fallback = fallback
        self._circuit_breaker = circuit_breaker
        self._max_retries = max_retries

    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, str]:
        try:
            text = await self._retry_call(
                lambda: self._circuit_breaker.call(
                    self._primary.generate_text,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
            )
            return text, self._primary.provider_name
        except Exception as primary_error:
            logger.warning(
                "llm_primary_failed",
                extra={
                    "provider": self._primary.provider_name,
                    "error": str(primary_error),
                    "circuit_state": self._circuit_breaker.state,
                },
            )

        try:
            text = await self._retry_call(
                lambda: self._fallback.generate_text(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
            )
            return text, self._fallback.provider_name
        except Exception as fallback_error:
            logger.error(
                "llm_fallback_failed",
                extra={"provider": self._fallback.provider_name, "error": str(fallback_error)},
            )
            raise ServiceUnavailableError("All LLM providers are unavailable") from fallback_error

    async def _retry_call(self, operation):
        last_error = None
        for attempt in range(self._max_retries + 1):
            try:
                return await operation()
            except Exception as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    break
                await asyncio.sleep(0.5 * (2**attempt))

        raise last_error if last_error else ServiceUnavailableError("LLM request failed")
