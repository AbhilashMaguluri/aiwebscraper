from __future__ import annotations

from typing import Protocol


class LLMPort(Protocol):
    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, str]:
        ...
