from __future__ import annotations

import asyncio
import logging

import numpy as np

from app.application.interfaces.embedding import EmbeddingPort


logger = logging.getLogger(__name__)

# BGE models require a query instruction prefix for asymmetric retrieval.
_BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
_BGE_IDENTIFIERS = ("bge-", "bge_")


class SentenceTransformerEmbedder(EmbeddingPort):
    """Production-grade embedder with BGE query-prefix support."""

    def __init__(self, model_name: str):
        self._model_name = model_name
        self._model = None
        self._lock = asyncio.Lock()
        self._is_bge = any(tag in model_name.lower() for tag in _BGE_IDENTIFIERS)

    async def embed_texts(self, texts: list[str]) -> np.ndarray:
        """Embed document chunks (no prefix)."""
        if not texts:
            return np.empty((0, 0), dtype=np.float32)

        model = await self._get_model()
        vectors = await asyncio.to_thread(
            model.encode,
            texts,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
            batch_size=32,
        )
        return np.asarray(vectors, dtype=np.float32)

    async def embed_query(self, text: str) -> np.ndarray:
        """Embed a user query (with BGE prefix if applicable)."""
        query = f"{_BGE_QUERY_PREFIX}{text}" if self._is_bge else text
        model = await self._get_model()
        vector = await asyncio.to_thread(
            model.encode,
            [query],
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return np.asarray(vector, dtype=np.float32)

    async def _get_model(self):
        if self._model is not None:
            return self._model

        async with self._lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer

                logger.info("loading_embedding_model", extra={"model": self._model_name})
                self._model = await asyncio.to_thread(SentenceTransformer, self._model_name)
        return self._model
