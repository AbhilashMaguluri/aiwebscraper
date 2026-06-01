from __future__ import annotations

import logging
from collections import Counter
from uuid import uuid4

import numpy as np

from app.application.interfaces.embedding import EmbeddingPort
from app.application.interfaces.scraper import ScraperPort
from app.application.interfaces.vector_store import VectorStorePort
from app.application.services.chunker import chunk_text
from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.domain.entities import IngestionStatus, TextChunk
from app.domain.schemas import IngestionRequest
from app.infrastructure.repositories.ingestion_repository import IngestionRepository


logger = logging.getLogger(__name__)


class IngestionService:
    def __init__(
        self,
        *,
        settings: Settings,
        repository: IngestionRepository,
        scraper: ScraperPort,
        embedder: EmbeddingPort,
        vector_store: VectorStorePort,
    ):
        self._settings = settings
        self._repository = repository
        self._scraper = scraper
        self._embedder = embedder
        self._vector_store = vector_store

    async def create_ingestion(self, request: IngestionRequest):
        ingestion_id = f"ing_{uuid4().hex}"
        return await self._repository.create(ingestion_id, request.url)

    async def process_ingestion(self, ingestion_id: str, request: IngestionRequest) -> None:
        await self._repository.update_status(ingestion_id, status=IngestionStatus.RUNNING)

        try:
            # ── Step 1: Crawl ───────────────────────────────────────────
            pages = await self._scraper.crawl(
                url=request.url,
                max_pages=min(request.max_pages, self._settings.max_pages_per_ingestion),
                max_depth=min(request.max_depth, self._settings.max_depth_per_ingestion),
            )
            if not pages:
                # Fix 11: Surface diagnostic info from the scraper
                summary = {}
                if hasattr(self._scraper, "get_crawl_summary"):
                    summary = self._scraper.get_crawl_summary()
                visited = summary.get("visited", 0)
                top_reasons = summary.get("top_reasons", {})
                reason_str = ", ".join(f"{k}={v}" for k, v in top_reasons.items()) if top_reasons else "unknown"
                raise ValidationAppError(
                    f"No crawlable pages found. Visited {visited} URLs, "
                    f"all skipped. Reasons: {reason_str}. "
                    f"Tip: check if the site blocks bots or requires JS rendering."
                )

            logger.info(
                "ingestion_crawl_completed",
                extra={"ingestion_id": ingestion_id, "pages_crawled": len(pages)},
            )

            # ── Step 2: Remove boilerplate ──────────────────────────────
            page_dicts = [{"url": p.url, "title": p.title, "text": p.text} for p in pages]
            page_dicts = _remove_boilerplate(page_dicts)

            # ── Step 3: Semantic chunking ───────────────────────────────
            all_raw_chunks: list[dict] = []
            for page in page_dicts:
                raw_chunks = chunk_text(
                    text=page["text"],
                    title=page.get("title", ""),
                    source_url=page["url"],
                    target_size=self._settings.chunk_size,
                    max_size=max(self._settings.chunk_size + 200, 1200),
                    overlap_sentences=2,
                )
                all_raw_chunks.extend(raw_chunks)

            if not all_raw_chunks:
                raise ValidationAppError("Crawled pages did not contain usable text")

            logger.info(
                "ingestion_chunking_completed",
                extra={
                    "ingestion_id": ingestion_id,
                    "total_chunks": len(all_raw_chunks),
                },
            )

            # ── Step 4: Build TextChunk entities ────────────────────────
            chunks: list[TextChunk] = []
            for idx, raw in enumerate(all_raw_chunks):
                chunk_id = f"{ingestion_id}:{idx}"
                chunks.append(
                    TextChunk(
                        chunk_id=chunk_id,
                        ingestion_id=ingestion_id,
                        source_url=raw.get("source_url", ""),
                        chunk_index=idx,
                        content=raw["text"],
                    )
                )

            # ── Step 5: Embed ───────────────────────────────────────────
            vectors = await self._embed_chunks(chunks)

            # ── Step 6: Store in hybrid index ───────────────────────────
            await self._vector_store.upsert(
                namespace=ingestion_id,
                vectors=vectors,
                chunks=chunks,
            )

            await self._repository.update_status(
                ingestion_id,
                status=IngestionStatus.COMPLETED,
                total_pages=len(pages),
                total_chunks=len(chunks),
                error_message=None,
            )

            logger.info(
                "ingestion_completed",
                extra={
                    "ingestion_id": ingestion_id,
                    "total_pages": len(pages),
                    "total_chunks": len(chunks),
                },
            )

        except ValidationAppError as exc:
            await self._repository.update_status(
                ingestion_id,
                status=IngestionStatus.FAILED,
                error_message=exc.message,
            )
        except Exception as exc:
            logger.exception("ingestion_processing_failed", extra={"ingestion_id": ingestion_id})
            await self._repository.update_status(
                ingestion_id,
                status=IngestionStatus.FAILED,
                error_message="Ingestion failed during processing",
            )

    async def _embed_chunks(self, chunks: list[TextChunk]) -> np.ndarray:
        batch_size = max(1, self._settings.embedding_batch_size)
        vectors: list[np.ndarray] = []
        for idx in range(0, len(chunks), batch_size):
            batch = chunks[idx : idx + batch_size]
            batch_vectors = await self._embedder.embed_texts([chunk.content for chunk in batch])
            vectors.append(batch_vectors)

        if not vectors:
            return np.empty((0, 0), dtype=np.float32)
        return np.vstack(vectors).astype(np.float32)


def _remove_boilerplate(pages: list[dict]) -> list[dict]:
    """Remove lines that appear on >70% of pages (navigation, footers, etc.)."""
    if len(pages) < 3:
        return pages

    line_counts: Counter[str] = Counter()
    for page in pages:
        for line in set(page["text"].split("\n")):
            line = line.strip()
            if 20 < len(line) < 200:
                line_counts[line] += 1

    threshold = max(2, int(len(pages) * 0.7))
    boilerplate = {line for line, count in line_counts.items() if count >= threshold}

    if not boilerplate:
        return pages

    logger.info(
        "boilerplate_removal",
        extra={"boilerplate_lines": len(boilerplate), "total_pages": len(pages)},
    )

    for page in pages:
        page["text"] = "\n".join(
            line for line in page["text"].split("\n") if line.strip() not in boilerplate
        )

    return pages
