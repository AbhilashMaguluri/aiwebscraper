from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.domain.entities import IngestionRecord, IngestionStatus


class IngestionRepository:
    def __init__(self, db_path: str):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    async def create(self, ingestion_id: str, url: str) -> IngestionRecord:
        return await asyncio.to_thread(self._create_sync, ingestion_id, url)

    async def get(self, ingestion_id: str) -> IngestionRecord | None:
        return await asyncio.to_thread(self._get_sync, ingestion_id)

    async def update_status(
        self,
        ingestion_id: str,
        *,
        status: IngestionStatus,
        total_pages: int | None = None,
        total_chunks: int | None = None,
        error_message: str | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._update_status_sync,
            ingestion_id,
            status,
            total_pages,
            total_chunks,
            error_message,
        )

    async def list_paginated(self, page: int, size: int) -> tuple[list[IngestionRecord], int]:
        return await asyncio.to_thread(self._list_paginated_sync, page, size)

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ingestions (
                    ingestion_id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    total_pages INTEGER NOT NULL DEFAULT 0,
                    total_chunks INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ingestions_created_at
                ON ingestions(created_at DESC)
                """
            )
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _create_sync(self, ingestion_id: str, url: str) -> IngestionRecord:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ingestions (
                    ingestion_id, url, status, created_at, updated_at, total_pages, total_chunks
                ) VALUES (?, ?, ?, ?, ?, 0, 0)
                """,
                (ingestion_id, url, IngestionStatus.QUEUED.value, now, now),
            )
            conn.commit()
        return self._get_sync(ingestion_id)  # type: ignore[return-value]

    def _get_sync(self, ingestion_id: str) -> IngestionRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ingestions WHERE ingestion_id = ?",
                (ingestion_id,),
            ).fetchone()

        if row is None:
            return None
        return self._row_to_record(row)

    def _update_status_sync(
        self,
        ingestion_id: str,
        status: IngestionStatus,
        total_pages: int | None,
        total_chunks: int | None,
        error_message: str | None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            current = conn.execute(
                "SELECT total_pages, total_chunks FROM ingestions WHERE ingestion_id = ?",
                (ingestion_id,),
            ).fetchone()
            if not current:
                return

            next_total_pages = total_pages if total_pages is not None else current["total_pages"]
            next_total_chunks = total_chunks if total_chunks is not None else current["total_chunks"]

            conn.execute(
                """
                UPDATE ingestions
                SET status = ?, updated_at = ?, total_pages = ?, total_chunks = ?, error_message = ?
                WHERE ingestion_id = ?
                """,
                (
                    status.value,
                    now,
                    next_total_pages,
                    next_total_chunks,
                    error_message,
                    ingestion_id,
                ),
            )
            conn.commit()

    def _list_paginated_sync(self, page: int, size: int) -> tuple[list[IngestionRecord], int]:
        offset = (page - 1) * size
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM ingestions
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (size, offset),
            ).fetchall()

            total = conn.execute("SELECT COUNT(*) AS total FROM ingestions").fetchone()["total"]

        return [self._row_to_record(row) for row in rows], int(total)

    def _row_to_record(self, row: sqlite3.Row) -> IngestionRecord:
        return IngestionRecord(
            ingestion_id=row["ingestion_id"],
            url=row["url"],
            status=IngestionStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            total_pages=int(row["total_pages"]),
            total_chunks=int(row["total_chunks"]),
            error_message=row["error_message"],
        )
