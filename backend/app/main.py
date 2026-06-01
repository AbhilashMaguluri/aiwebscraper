from __future__ import annotations

import logging
import os

from fastapi.encoders import jsonable_encoder
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.dependencies import get_container
from app.api.routers.chat import router as chat_router
from app.api.routers.health import router as health_router
from app.api.routers.ingestion import router as ingestion_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.middleware import (
    APIKeyAuthMiddleware,
    BodySizeLimitMiddleware,
    ErrorHandlingMiddleware,
    IdempotencyMiddleware,
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)


settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)
container = get_container()

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=settings.max_request_body_bytes)
app.add_middleware(
    APIKeyAuthMiddleware,
    enabled=settings.require_api_key,
    valid_keys=settings.api_keys,
    exempt_paths={"/healthz", "/readyz", "/metrics", "/docs", "/openapi.json"},
)
app.add_middleware(RateLimitMiddleware, limiter=container.rate_limiter)
app.add_middleware(
    IdempotencyMiddleware,
    store=container.idempotency_store,
    enabled_paths={f"{settings.api_prefix}/ingestions", f"{settings.api_prefix}/chat"},
)
app.add_middleware(ErrorHandlingMiddleware)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    request_id = getattr(request.state, "request_id", None)

    try:
        body_bytes = await request.body()
        body_str = body_bytes.decode("utf-8", errors="replace")
    except Exception:
        body_str = "<could not read body>"

    raw_errors = exc.errors()

    safe_errors = []
    for item in raw_errors:
        ctx = item.get("ctx")
        if isinstance(ctx, dict):
            item["ctx"] = {key: str(value) for key, value in ctx.items()}
        elif ctx is not None:
            item["ctx"] = str(ctx)
        safe_errors.append(item)

    logger.error(
        "request_validation_failed",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "query": request.url.query,
            "content_type": request.headers.get("content-type"),
            "body_preview": body_str[:2048],
            "errors": safe_errors,
        },
    )

    return JSONResponse(
        status_code=422,
        content={
            "error_code": "REQUEST_VALIDATION_ERROR",
            "message": "Request validation failed",
            "details": jsonable_encoder(safe_errors),
            "request_id": request_id,
        },
    )


@app.on_event("startup")
async def startup_log_configuration() -> None:
    logger.info(
        "application_env_inputs",
        extra={
            "env_inputs": {
                "ENV": os.getenv("ENV"),
                "ALLOWED_ORIGINS": os.getenv("ALLOWED_ORIGINS"),
                "API_KEYS": os.getenv("API_KEYS"),
                "REQUIRE_API_KEY": os.getenv("REQUIRE_API_KEY"),
            }
        },
    )
    logger.info("application_startup", extra={"settings": settings.safe_log_dict()})


@app.get("/")
async def root():
    return {"service": settings.app_name, "status": "online"}


app.include_router(health_router)
app.include_router(ingestion_router, prefix=settings.api_prefix)
app.include_router(chat_router, prefix=settings.api_prefix)
