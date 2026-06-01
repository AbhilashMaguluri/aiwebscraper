from __future__ import annotations

from typing import Protocol

import numpy as np


class EmbeddingPort(Protocol):
    async def embed_texts(self, texts: list[str]) -> np.ndarray:
        ...

    async def embed_query(self, text: str) -> np.ndarray:
        """Embed a single user query (with model-specific prefix if needed)."""
        ...
