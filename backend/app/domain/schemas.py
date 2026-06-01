from __future__ import annotations

from datetime import datetime
import logging
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.config import get_settings
from app.core.security import is_safe_crawl_url, normalize_url, sanitize_text_input


logger = logging.getLogger(__name__)


class IngestionRequest(BaseModel):
    url: str = Field(description="The website URL to ingest")
    max_pages: int = Field(default=10, ge=1, le=100, description="Max pages to crawl")
    max_depth: int = Field(default=2, ge=0, le=6, description="Max depth to crawl")

    @field_validator("url", mode="before")
    @classmethod
    def validate_url(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Invalid URL format: URL must be a string")

        url_str = value.strip()
        if not url_str:
            raise ValueError("Invalid URL format: URL cannot be empty")

        try:
            normalized = normalize_url(url_str)
        except ValueError as exc:
            raise ValueError(f"Invalid URL format: {exc}") from exc

        settings = get_settings()
        allow_private = settings.env == "development"

        if not is_safe_crawl_url(normalized, allow_private=allow_private):
            if allow_private:
                raise ValueError("Invalid URL format: URL is unreachable or invalid")

            raise ValueError(
                "Blocked URL (SSRF): localhost and private network targets are not allowed in production"
            )

        logger.debug(
            "ingestion_url_validated",
            extra={"normalized_url": normalized, "allow_private": allow_private},
        )
        return normalized


class IngestionAcceptedResponse(BaseModel):
    ingestion_id: str
    status: Literal["queued", "running", "completed", "failed"]
    submitted_at: datetime


class IngestionStatusResponse(BaseModel):
    ingestion_id: str
    url: str
    status: Literal["queued", "running", "completed", "failed"]
    total_pages: int
    total_chunks: int
    created_at: datetime
    updated_at: datetime
    error_message: str | None = None


class IngestionListResponse(BaseModel):
    page: int
    size: int
    total: int
    items: list[IngestionStatusResponse]


class ChatRequest(BaseModel):
    ingestion_id: str = Field(min_length=8, max_length=128)
    question: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=15)

    @field_validator("question")
    @classmethod
    def sanitize_question(cls, value: str) -> str:
        cleaned = sanitize_text_input(value, max_len=4000)
        if not cleaned:
            raise ValueError("Question cannot be empty")
        return cleaned


class SourceSnippet(BaseModel):
    chunk_id: str
    source_url: str
    score: float
    excerpt: str


class ChatResponse(BaseModel):
    answer: str
    provider: str
    latency_ms: int
    sources: list[SourceSnippet]


class ErrorEnvelope(BaseModel):
    error_code: str
    message: str
    request_id: str | None = None
