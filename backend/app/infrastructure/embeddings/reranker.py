from __future__ import annotations

import asyncio
from typing import Any


class Reranker:
    def __init__(self, model_name: str = "BAAI/bge-reranker-base"):
        self._model_name = model_name
        self._model = None
        self._lock = asyncio.Lock()

    async def rerank(self, query: str, docs: list[dict[str, Any]], top_k: int = 5) -> list[dict[str, Any]]:
        if not docs:
            return []

        model = await self._get_model()
        pairs = [[query, item["text"]] for item in docs]
        scores = await asyncio.to_thread(
            model.predict,
            pairs,
            batch_size=16,
            show_progress_bar=False,
        )

        for item, score in zip(docs, scores):
            item["rerank_score"] = float(score)

        return sorted(docs, key=lambda value: value["rerank_score"], reverse=True)[:top_k]

    async def _get_model(self):
        if self._model is not None:
            return self._model

        async with self._lock:
            if self._model is None:
                from sentence_transformers import CrossEncoder

                self._model = await asyncio.to_thread(
                    CrossEncoder,
                    self._model_name,
                    max_length=512,
                )

        return self._model
