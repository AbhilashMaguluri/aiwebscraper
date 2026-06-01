from __future__ import annotations

import asyncio

from app.application.services.ingestion_service import IngestionService
from app.core.errors import ConflictError
from app.domain.schemas import IngestionRequest


class IngestionTaskManager:
    def __init__(self, service: IngestionService, max_concurrency: int):
        self._service = service
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._tasks: dict[str, asyncio.Task] = {}
        self._lock = asyncio.Lock()

    async def submit(self, ingestion_id: str, request: IngestionRequest) -> None:
        async with self._lock:
            task = self._tasks.get(ingestion_id)
            if task is not None and not task.done():
                raise ConflictError("Ingestion task already running")

            new_task = asyncio.create_task(
                self._run_task(ingestion_id, request),
                name=f"ingestion-{ingestion_id}",
            )
            self._tasks[ingestion_id] = new_task
            new_task.add_done_callback(lambda _: self._tasks.pop(ingestion_id, None))

    async def _run_task(self, ingestion_id: str, request: IngestionRequest) -> None:
        async with self._semaphore:
            await self._service.process_ingestion(ingestion_id, request)
