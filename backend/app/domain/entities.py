from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class IngestionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(slots=True)
class CrawledPage:
    url: str
    title: str
    text: str


@dataclass(slots=True)
class TextChunk:
    chunk_id: str
    ingestion_id: str
    source_url: str
    chunk_index: int
    content: str


@dataclass(slots=True)
class SearchHit:
    chunk_id: str
    source_url: str
    content: str
    score: float


@dataclass(slots=True)
class IngestionRecord:
    ingestion_id: str
    url: str
    status: IngestionStatus
    created_at: datetime
    updated_at: datetime
    total_pages: int = 0
    total_chunks: int = 0
    error_message: str | None = None
