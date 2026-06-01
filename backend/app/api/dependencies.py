from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from app.application.services.chat_service import ChatService
from app.application.services.ingestion_service import IngestionService
from app.application.services.task_manager import IngestionTaskManager
from app.core.circuit_breaker import CircuitBreaker
from app.core.config import Settings, get_settings
from app.core.idempotency import IdempotencyStore
from app.core.rate_limiter import TokenBucketLimiter
from app.infrastructure.cache.redis_cache import OptionalRedisCache
from app.infrastructure.embeddings.reranker import Reranker
from app.infrastructure.embeddings.sentence_transformer_embedder import SentenceTransformerEmbedder
from app.infrastructure.llm.failover_router import FailoverLLMRouter
from app.infrastructure.llm.groq_provider import GroqLLMProvider
from app.infrastructure.llm.together_provider import TogetherLLMProvider
from app.infrastructure.repositories.ingestion_repository import IngestionRepository
from app.infrastructure.scraping.website_scraper import AsyncWebsiteScraper
from app.infrastructure.vectorstore.hybrid_store import HybridStore


logger = logging.getLogger(__name__)


class ServiceContainer:
    def __init__(self, settings: Settings):
        self.settings = settings

        Path(self.settings.vector_store_path).mkdir(parents=True, exist_ok=True)
        Path(self.settings.metadata_db_path).parent.mkdir(parents=True, exist_ok=True)

        self.rate_limiter = TokenBucketLimiter(settings.rate_limit_per_minute)
        self.idempotency_store = IdempotencyStore(ttl_seconds=settings.idempotency_ttl_seconds)

        self.repository = IngestionRepository(settings.metadata_db_path)

        # ── JS Renderer (singleton, created once) ───────────────────────
        self.scraper = AsyncWebsiteScraper(
            timeout_seconds=settings.crawl_timeout_seconds,
            max_concurrency=settings.crawl_max_concurrency,
            user_agent=settings.crawl_user_agent,
            max_retries=settings.crawl_max_retries,
            enable_playwright=settings.enable_playwright and settings.enable_js_rendering,
            playwright_timeout_ms=settings.playwright_timeout_ms,
            playwright_wait_after_load_ms=settings.playwright_wait_after_load_ms,
            js_content_threshold=settings.js_content_threshold,
            skip_binary_content_types=settings.skip_binary_content_types,
            playwright_headless=settings.playwright_headless,
        )

        # ── Embedder (BGE with query prefix support) ────────────────────
        self.embedder = SentenceTransformerEmbedder(settings.embeddings_model_name)

        # ── Cross-encoder reranker ──────────────────────────────────────
        self.reranker = Reranker(model_name=settings.reranker_model_name)

        # ── Hybrid vector store (FAISS + BM25) ──────────────────────────
        self.vector_store = HybridStore(settings.vector_store_path)

        self.cache = OptionalRedisCache(settings.redis_url)

        self.primary_llm = GroqLLMProvider(
            api_key=settings.groq_api_key,
            model=settings.groq_model,
            timeout_seconds=settings.llm_timeout_seconds,
        )
        self.fallback_llm = TogetherLLMProvider(
            api_key=settings.together_api_key,
            model=settings.together_model,
            timeout_seconds=settings.llm_timeout_seconds,
        )
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=settings.circuit_breaker_failure_threshold,
            recovery_timeout_seconds=settings.circuit_breaker_recovery_seconds,
        )
        self.llm_router = FailoverLLMRouter(
            primary=self.primary_llm,
            fallback=self.fallback_llm,
            circuit_breaker=self.circuit_breaker,
            max_retries=settings.llm_max_retries,
        )

        self.ingestion_service = IngestionService(
            settings=settings,
            repository=self.repository,
            scraper=self.scraper,
            embedder=self.embedder,
            vector_store=self.vector_store,
        )
        self.chat_service = ChatService(
            settings=settings,
            repository=self.repository,
            embedder=self.embedder,
            vector_store=self.vector_store,
            reranker=self.reranker,
            llm_router=self.llm_router,
            cache=self.cache,
        )
        self.task_manager = IngestionTaskManager(
            service=self.ingestion_service,
            max_concurrency=settings.ingestion_worker_concurrency,
        )


@lru_cache
def get_container() -> ServiceContainer:
    settings = get_settings()
    return ServiceContainer(settings)
