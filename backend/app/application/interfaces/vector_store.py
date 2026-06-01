from __future__ import annotations

from typing import Any, Protocol

import numpy as np

from app.domain.entities import TextChunk


class VectorStorePort(Protocol):
    async def upsert(self, namespace: str, vectors: np.ndarray, chunks: list[TextChunk]) -> None:
        ...

    async def search(
        self,
        namespace: str,
        query_vector: np.ndarray,
        top_k: int,
        query_text: str | None = None,
        *,
        k_vector: int | None = None,
        k_bm25: int | None = None,
        alpha: float = 0.6,
    ) -> list[dict[str, Any]]:
        ...
