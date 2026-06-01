from __future__ import annotations

import asyncio
import json
import re
import threading
from pathlib import Path
from typing import Any

import faiss
import numpy as np
from rank_bm25 import BM25Okapi

from app.core.security import sha256_digest


TOKEN_RE = re.compile(r"\w+")


def tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


class HybridStore:
    def __init__(self, base_path: str):
        self._base_path = Path(base_path)
        self._base_path.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()

    async def build(self, namespace: str, embeddings: np.ndarray, chunks: list[dict[str, Any]]) -> None:
        await asyncio.to_thread(self._build_sync, namespace, embeddings, chunks)

    async def upsert(self, namespace: str, vectors: np.ndarray, chunks: list[Any]) -> None:
        normalized_chunks = [
            {
                "text": chunk.content,
                "source_url": chunk.source_url,
                "chunk_id": chunk.chunk_id,
                "chunk_index": chunk.chunk_index,
            }
            for chunk in chunks
        ]
        await self.build(namespace=namespace, embeddings=vectors, chunks=normalized_chunks)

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
        return await asyncio.to_thread(
            self._search_sync,
            namespace,
            query_vector,
            top_k,
            query_text,
            k_vector,
            k_bm25,
            alpha,
        )

    def _build_sync(self, namespace: str, embeddings: np.ndarray, chunks: list[dict[str, Any]]) -> None:
        if embeddings.ndim != 2:
            raise ValueError("embeddings must be 2D")
        if embeddings.shape[0] != len(chunks):
            raise ValueError("Number of embeddings and chunks must match")
        if embeddings.shape[0] == 0:
            raise ValueError("Cannot build index with empty embeddings")

        vectors = np.asarray(embeddings, dtype=np.float32)
        vectors = self._normalize_vectors(vectors)

        dim = vectors.shape[1]
        index = faiss.IndexFlatIP(dim)
        index.add(vectors)

        paths = self._paths_for_namespace(namespace)
        lock = self._get_lock(namespace)

        tokenized = [tokenize(chunk.get("text", "")) for chunk in chunks]

        with lock:
            faiss.write_index(index, str(paths["index"]))
            payload = {"chunks": chunks, "tokenized": tokenized}
            paths["metadata"].write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")

    def _search_sync(
        self,
        namespace: str,
        query_vector: np.ndarray,
        top_k: int,
        query_text: str | None,
        k_vector: int | None,
        k_bm25: int | None,
        alpha: float,
    ) -> list[dict[str, Any]]:
        paths = self._paths_for_namespace(namespace)
        if not paths["index"].exists() or not paths["metadata"].exists():
            return []

        lock = self._get_lock(namespace)
        with lock:
            index = faiss.read_index(str(paths["index"]))
            data = json.loads(paths["metadata"].read_text(encoding="utf-8"))

        chunks: list[dict[str, Any]] = data.get("chunks", [])
        tokenized: list[list[str]] = data.get("tokenized", [])
        if not chunks:
            return []

        qvec = np.asarray(query_vector, dtype=np.float32)
        if qvec.ndim == 1:
            qvec = qvec.reshape(1, -1)
        elif qvec.ndim != 2:
            raise ValueError("query_vector must be 1D or 2D")

        qvec = self._normalize_vectors(qvec)

        k_vector_eff = max(1, min(k_vector or top_k, len(chunks)))
        k_bm25_eff = max(1, min(k_bm25 or top_k, len(chunks)))

        scores_v, ids_v = index.search(qvec, k_vector_eff)
        vec_scores = {
            int(chunk_idx): float(score)
            for chunk_idx, score in zip(ids_v[0], scores_v[0])
            if int(chunk_idx) >= 0
        }

        if not query_text:
            ordered = sorted(vec_scores.items(), key=lambda item: item[1], reverse=True)
            output: list[dict[str, Any]] = []
            for chunk_idx, score in ordered[:top_k]:
                row = dict(chunks[chunk_idx])
                row["score"] = score
                row["chunk_idx"] = chunk_idx
                output.append(row)
            return output

        bm25 = BM25Okapi(tokenized)
        bm_array = bm25.get_scores(tokenize(query_text))
        top_bm = np.argsort(bm_array)[::-1][:k_bm25_eff]
        max_bm = float(bm_array.max()) if float(bm_array.max()) > 0 else 1.0
        bm_scores = {int(idx): float(bm_array[idx]) / max_bm for idx in top_bm}

        all_ids = set(vec_scores) | set(bm_scores)
        fused: list[dict[str, Any]] = []

        for chunk_idx in all_ids:
            score = alpha * vec_scores.get(chunk_idx, 0.0) + (1.0 - alpha) * bm_scores.get(chunk_idx, 0.0)
            row = dict(chunks[chunk_idx])
            row["score"] = float(score)
            row["chunk_idx"] = int(chunk_idx)
            fused.append(row)

        fused.sort(key=lambda item: item["score"], reverse=True)
        return fused[: max(k_vector_eff, k_bm25_eff, top_k)]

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
