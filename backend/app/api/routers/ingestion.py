from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import ServiceContainer, get_container
from app.core.errors import ResourceNotFoundError
from app.domain.schemas import (
    IngestionAcceptedResponse,
    IngestionListResponse,
    IngestionRequest,
    IngestionStatusResponse,
)


router = APIRouter(prefix="/ingestions", tags=["ingestion"])
logger = logging.getLogger(__name__)


@router.post("", response_model=IngestionAcceptedResponse, status_code=202)
async def submit_ingestion(
    request: IngestionRequest,
    http_request: Request,
    container: ServiceContainer = Depends(get_container),
):
    request_id = getattr(http_request.state, "request_id", None)
    logger.info(
        "ingestion_request_model_parsed",
        extra={
            "request_id": request_id,
            "url": request.url,
            "max_pages": request.max_pages,
            "max_depth": request.max_depth,
        },
    )

    record = await container.ingestion_service.create_ingestion(request)
    await container.task_manager.submit(record.ingestion_id, request)

    logger.info(
        "ingestion_queued",
        extra={"request_id": request_id, "ingestion_id": record.ingestion_id},
    )
    return IngestionAcceptedResponse(
        ingestion_id=record.ingestion_id,
        status=record.status.value,
        submitted_at=record.created_at,
    )


@router.get("/{ingestion_id}", response_model=IngestionStatusResponse)
async def get_ingestion_status(
    ingestion_id: str,
    container: ServiceContainer = Depends(get_container),
):
    record = await container.repository.get(ingestion_id)
    if not record:
        raise ResourceNotFoundError("Ingestion record not found")

    return IngestionStatusResponse(
        ingestion_id=record.ingestion_id,
        url=record.url,
        status=record.status.value,
        total_pages=record.total_pages,
        total_chunks=record.total_chunks,
        created_at=record.created_at,
        updated_at=record.updated_at,
        error_message=record.error_message,
    )


@router.get("", response_model=IngestionListResponse)
async def list_ingestions(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    container: ServiceContainer = Depends(get_container),
):
    records, total = await container.repository.list_paginated(page=page, size=size)
    items = [
        IngestionStatusResponse(
            ingestion_id=item.ingestion_id,
            url=item.url,
            status=item.status.value,
            total_pages=item.total_pages,
            total_chunks=item.total_chunks,
            created_at=item.created_at,
            updated_at=item.updated_at,
            error_message=item.error_message,
        )
        for item in records
    ]
    return IngestionListResponse(page=page, size=size, total=total, items=items)
