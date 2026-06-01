from __future__ import annotations

import httpx

from app.core.errors import RetryableDependencyError, ServiceUnavailableError


class TogetherLLMProvider:
    provider_name = "together"

    def __init__(self, api_key: str | None, model: str, timeout_seconds: float):
        self._api_key = api_key
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._endpoint = "https://api.together.xyz/v1/chat/completions"

    async def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> str:
        if not self._api_key:
            raise ServiceUnavailableError("Together API key is not configured")

        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                response = await client.post(self._endpoint, json=payload, headers=headers)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RetryableDependencyError("Together request failed") from exc

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise RetryableDependencyError("Together response parsing failed") from exc

        if not content or not isinstance(content, str):
            raise RetryableDependencyError("Together returned an empty answer")
        return content.strip()
