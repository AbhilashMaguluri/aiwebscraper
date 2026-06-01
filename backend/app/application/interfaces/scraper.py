from __future__ import annotations

from typing import Protocol

from app.domain.entities import CrawledPage


class ScraperPort(Protocol):
    async def crawl(self, *, url: str, max_pages: int, max_depth: int) -> list[CrawledPage]:
        ...
