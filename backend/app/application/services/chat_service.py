from __future__ import annotations

import json
import logging
import time
from typing import Any

from app.application.interfaces.cache import CachePort
from app.application.interfaces.embedding import EmbeddingPort
from app.application.interfaces.llm import LLMPort
from app.application.interfaces.vector_store import VectorStorePort
from app.application.services.prompts import SYSTEM_PROMPT, build_user_prompt
from app.core.config import Settings
from app.core.errors import ConflictError, ResourceNotFoundError
from app.core.security import sha256_digest
from app.domain.entities import IngestionStatus
from app.domain.schemas import ChatRequest, ChatResponse, SourceSnippet
from app.infrastructure.embeddings.reranker import Reranker
from app.infrastructure.repositories.ingestion_repository import IngestionRepository


logger = logging.getLogger(__name__)

# Minimum reranker score to consider a chunk "relevant".
# BGE-reranker scores are logits; -2.0 is a reasonable floor.
_RERANK_RELEVANCE_FLOOR = -2.0

_NO_ANSWER = (
    "The provided website content does not contain information "
    "to answer this question."
)


class ChatService:
    def __init__(
        self,
        *,
        settings: Settings,
        repository: IngestionRepository,
        embedder: EmbeddingPort,
        vector_store: VectorStorePort,
        reranker: Reranker,
        llm_router: LLMPort,
        cache: CachePort,
    ):
        self._settings = settings
        self._repository = repository
        self._embedder = embedder
        self._vector_store = vector_store
        self._reranker = reranker
        self._llm_router = llm_router
        self._cache = cache

    async def ask(self, request: ChatRequest) -> ChatResponse:
        logger.info(
            "chat_question_received",
            extra={
                "ingestion_id": request.ingestion_id,
                "top_k": request.top_k,
                "question_preview": request.question[:240],
            },
        )

        # ── Validate ingestion ──────────────────────────────────────────
        record = await self._repository.get(request.ingestion_id)
        if not record:
            raise ResourceNotFoundError("Please ingest a website first")
        if record.status != IngestionStatus.COMPLETED:
            raise ConflictError("Indexing website... Please wait until ingestion completes")

        # ── Cache lookup ────────────────────────────────────────────────
        cache_key = sha256_digest(
            f"{request.ingestion_id}:{request.top_k}:{request.question.strip().lower()}"
        )
        cached = await self._cache.get(cache_key)
        if cached:
            return ChatResponse.model_validate_json(cached)

        started = time.perf_counter()
        question = request.question.strip()

        if record.total_chunks <= 0:
            return await self._empty_response(cache_key, started, "retrieval")

        # ── Step 1: Embed query (with BGE prefix) ───────────────────────
        query_vector = await self._embedder.embed_query(question)

        # ── Step 2: Hybrid search (BM25 + vector, RRF fusion) ───────────
        candidates = await self._vector_store.search(
            namespace=request.ingestion_id,
            query_vector=query_vector[0],
            top_k=30,
            query_text=question,
            k_vector=25,
            k_bm25=25,
            alpha=0.6,
        )

        logger.info(
            "chat_hybrid_search_completed",
            extra={
                "ingestion_id": request.ingestion_id,
                "candidate_count": len(candidates),
            },
        )

        if not candidates:
            return await self._no_context_response(cache_key, started)

        # ── Step 3: Cross-encoder reranking ─────────────────────────────
        reranked = await self._reranker.rerank(
            query=question,
            docs=candidates[:30],
            top_k=request.top_k,
        )

        # Filter by relevance floor
        strong = [c for c in reranked if c.get("rerank_score", -999) > _RERANK_RELEVANCE_FLOOR]

        logger.info(
            "chat_reranking_completed",
            extra={
                "ingestion_id": request.ingestion_id,
                "reranked_count": len(reranked),
                "strong_count": len(strong),
                "top_scores": [
                    round(c.get("rerank_score", 0), 3) for c in reranked[:5]
                ],
            },
        )

        if not strong:
            return await self._no_context_response(
                cache_key,
                started,
                weak_sources=reranked[:3],
            )

        # ── Step 4: Build grounded prompt ───────────────────────────────
        user_prompt = build_user_prompt(question, strong)

        # ── Step 5: LLM generation ──────────────────────────────────────
        answer_text, provider = await self._llm_router.generate(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_tokens,
        )

        normalized_answer = answer_text.strip()
        if not normalized_answer:
            normalized_answer = _NO_ANSWER

        # ── Build sources ───────────────────────────────────────────────
        sources = self._build_sources(request.ingestion_id, strong)
        latency_ms = int((time.perf_counter() - started) * 1000)

        response = ChatResponse(
            answer=normalized_answer,
            provider=provider,
            latency_ms=latency_ms,
            sources=sources,
        )

        logger.info(
            "chat_llm_response_generated",
            extra={
                "ingestion_id": request.ingestion_id,
                "provider": provider,
                "answer_preview": normalized_answer[:320],
                "sources_count": len(sources),
                "latency_ms": latency_ms,
            },
        )

        await self._cache.set(
            cache_key,
            json.dumps(response.model_dump(), ensure_ascii=True),
            self._settings.cache_ttl_seconds,
        )
        return response

    # ── Helpers ──────────────────────────────────────────────────────────

    def _build_sources(
        self, ingestion_id: str, chunks: list[dict[str, Any]]
    ) -> list[SourceSnippet]:
        return [
            SourceSnippet(
                chunk_id=f"{ingestion_id}:{c.get('chunk_idx', idx)}",
                source_url=c.get("source_url", ""),
                score=round(c.get("rerank_score", c.get("score", 0.0)), 3),
                excerpt=c.get("text", "")[:280],
            )
            for idx, c in enumerate(chunks)
        ]

    async def _empty_response(
        self, cache_key: str, started: float, provider: str
    ) -> ChatResponse:
        response = ChatResponse(
            answer="Please ingest a website first.",
            provider=provider,
            latency_ms=int((time.perf_counter() - started) * 1000),
            sources=[],
        )
        await self._cache.set(
            cache_key,
            response.model_dump_json(),
            self._settings.cache_ttl_seconds,
        )
        return response

    async def _no_context_response(
        self,
        cache_key: str,
        started: float,
        weak_sources: list[dict[str, Any]] | None = None,
    ) -> ChatResponse:
        sources = []
        if weak_sources:
            sources = [
                SourceSnippet(
                    chunk_id=f"weak:{c.get('chunk_idx', idx)}",
                    source_url=c.get("source_url", ""),
                    score=round(c.get("rerank_score", c.get("score", 0.0)), 3),
                    excerpt=c.get("text", "")[:240],
                )
                for idx, c in enumerate(weak_sources)
            ]

        response = ChatResponse(
            answer=_NO_ANSWER,
            provider="none",
            latency_ms=int((time.perf_counter() - started) * 1000),
            sources=sources,
        )
        await self._cache.set(
            cache_key,
            json.dumps(response.model_dump(), ensure_ascii=True),
            self._settings.cache_ttl_seconds,
        )
        return response
