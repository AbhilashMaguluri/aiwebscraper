from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import faiss
import numpy as np

from app.application.interfaces.vector_store import VectorStorePort
from app.core.security import sha256_digest
from app.domain.entities import SearchHit, TextChunk


class FaissVectorStore(VectorStorePort):
    def __init__(self, base_path: str):
        self._base_path = Path(base_path)
        self._base_path.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()

    async def upsert(self, namespace: str, vectors: np.ndarray, chunks: list[TextChunk]) -> None:
        await asyncio.to_thread(self._upsert_sync, namespace, vectors, chunks)

    async def search(self, namespace: str, query_vector: np.ndarray, top_k: int) -> list[SearchHit]:
        return await asyncio.to_thread(self._search_sync, namespace, query_vector, top_k)

    def _upsert_sync(self, namespace: str, vectors: np.ndarray, chunks: list[TextChunk]) -> None:
        if vectors.ndim != 2:
            raise ValueError("vectors must be 2D")
        if len(chunks) != vectors.shape[0]:
            raise ValueError("Number of vectors and chunks must match")
        if vectors.shape[0] == 0:
            raise ValueError("Cannot upsert empty vector set")

        vectors = np.asarray(vectors, dtype=np.float32)
        vectors = self._normalize_vectors(vectors)

        paths = self._paths_for_namespace(namespace)
        lock = self._get_lock(namespace)

        with lock:
            index = faiss.IndexFlatIP(vectors.shape[1])
            index.add(vectors)

            metadata = [
                {
                    "chunk_id": chunk.chunk_id,
                    "source_url": chunk.source_url,
                    "content": chunk.content,
                    "chunk_index": chunk.chunk_index,
                }
                for chunk in chunks
            ]

            faiss.write_index(index, str(paths["index"]))
            paths["metadata"].write_text(json.dumps(metadata, ensure_ascii=True), encoding="utf-8")

    def _search_sync(self, namespace: str, query_vector: np.ndarray, top_k: int) -> list[SearchHit]:
        paths = self._paths_for_namespace(namespace)
        if not paths["index"].exists() or not paths["metadata"].exists():
            return []

        lock = self._get_lock(namespace)
        with lock:
            index = faiss.read_index(str(paths["index"]))
            metadata = json.loads(paths["metadata"].read_text(encoding="utf-8"))

        if not metadata:
            return []

        qvec = np.asarray(query_vector, dtype=np.float32)
        if qvec.ndim != 1:
            raise ValueError("query_vector must be 1D")

        qvec = self._normalize_vectors(qvec.reshape(1, -1))
        scores, indices = index.search(qvec, top_k)

        results: list[SearchHit] = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0 or idx >= len(metadata):
                continue
            item = metadata[idx]
            results.append(
                SearchHit(
                    chunk_id=item["chunk_id"],
                    source_url=item["source_url"],
                    content=item["content"],
                    score=float(score),
                )
            )
        return results

    def _paths_for_namespace(self, namespace: str) -> dict[str, Path]:
        safe_name = sha256_digest(namespace)
        return {
            "index": self._base_path / f"{safe_name}.index",
            "metadata": self._base_path / f"{safe_name}.json",
        }

    def _normalize_vectors(self, vectors: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms = np.where(norms == 0.0, 1.0, norms)
        return vectors / norms

    def _get_lock(self, namespace: str) -> threading.Lock:
        with self._global_lock:
            if namespace not in self._locks:
                self._locks[namespace] = threading.Lock()
            return self._locks[namespace]
