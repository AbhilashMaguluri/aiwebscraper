from __future__ import annotations

import hashlib
import logging
import time
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import Counter, Histogram
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import StreamingResponse
from starlette.types import Message

from app.core.errors import AppError
from app.core.idempotency import IdempotencyStore
from app.core.rate_limiter import TokenBucketLimiter


logger = logging.getLogger(__name__)

REQUEST_COUNT = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "path", "status_code"],
)
REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "path"],
)


async def _buffer_body_for_downstream(request: Request) -> bytes:
    """Read and re-inject the request body so downstream handlers can read it again."""
    body = await request.body()

    async def receive() -> Message:
        return {"type": "http.request", "body": body, "more_body": False}

    request._receive = receive  # type: ignore[attr-defined]
    return body


class ErrorHandlingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = getattr(request.state, "request_id", None)
        try:
            return await call_next(request)
        except AppError as exc:
            logger.warning(
                "app_error",
                extra={
                    "error_code": exc.error_code,
                    "error_message": exc.message,
                    "request_id": request_id,
                },
            )
            return JSONResponse(
                status_code=exc.status_code,
                content={
                    "error_code": exc.error_code,
                    "message": exc.message,
                    "request_id": request_id,
                },
            )
        except Exception:
            logger.exception("unhandled_error", extra={"request_id": request_id})
            return JSONResponse(
                status_code=500,
                content={
                    "error_code": "INTERNAL_SERVER_ERROR",
                    "message": "An internal server error occurred",
                    "request_id": request_id,
                },
            )


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid4().hex
        request.state.request_id = request_id

        started = time.perf_counter()
        response = await call_next(request)

        elapsed = max(0.0, time.perf_counter() - started)
        path = request.url.path
        method = request.method
        status_code = str(response.status_code)

        REQUEST_COUNT.labels(method=method, path=path, status_code=status_code).inc()
        REQUEST_LATENCY.labels(method=method, path=path).observe(elapsed)

        response.headers["X-Request-ID"] = request_id
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-XSS-Protection"] = "0"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none';"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, max_body_bytes: int):
        super().__init__(app)
        self._max_body_bytes = max_body_bytes

    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > self._max_body_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "error_code": "PAYLOAD_TOO_LARGE",
                            "message": "Payload exceeds limit",
                        },
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error_code": "INVALID_CONTENT_LENGTH",
                        "message": "Content-Length header is invalid",
                    },
                )

        body = await _buffer_body_for_downstream(request)
        if len(body) > self._max_body_bytes:
            return JSONResponse(
                status_code=413,
                content={"error_code": "PAYLOAD_TOO_LARGE", "message": "Payload exceeds limit"},
            )

        if logger.isEnabledFor(logging.DEBUG):
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                logger.debug(
                    "incoming_request_body",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "body_size": len(body),
                        "body_preview": body[:2048].decode("utf-8", errors="replace"),
                    },
                )
        return await call_next(request)


class APIKeyAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, enabled: bool, valid_keys: list[str], exempt_paths: set[str]):
        super().__init__(app)
        self._enabled = enabled
        self._valid_keys = set(valid_keys)
        self._exempt_paths = exempt_paths

    async def dispatch(self, request: Request, call_next):
        if not self._enabled:
            return await call_next(request)
        if request.url.path in self._exempt_paths:
            return await call_next(request)

        incoming_key = request.headers.get("X-API-Key", "")
        if not incoming_key or incoming_key not in self._valid_keys:
            return JSONResponse(
                status_code=401,
                content={"error_code": "UNAUTHORIZED", "message": "Valid API key is required"},
            )
        return await call_next(request)


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, limiter: TokenBucketLimiter):
        super().__init__(app)
        self._limiter = limiter

    async def dispatch(self, request: Request, call_next):
        forwarded_for = request.headers.get("X-Forwarded-For", "")
        client_ip = forwarded_for.split(",")[0].strip() if forwarded_for else None
        if not client_ip and request.client:
            client_ip = request.client.host
        key = client_ip or "unknown"

        allowed, retry_after = self._limiter.allow(key)
        if not allowed:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(retry_after)},
                content={
                    "error_code": "RATE_LIMIT_EXCEEDED",
                    "message": "Too many requests. Please retry later.",
                },
            )
        return await call_next(request)


class IdempotencyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, store: IdempotencyStore, enabled_paths: set[str] | None = None):
        super().__init__(app)
        self._store = store
        self._enabled_paths = enabled_paths or set()

    async def dispatch(self, request: Request, call_next):
        if request.method not in {"POST", "PUT", "PATCH"}:
            return await call_next(request)
        if self._enabled_paths and request.url.path not in self._enabled_paths:
            return await call_next(request)

        idempotency_key = request.headers.get("Idempotency-Key")
        if not idempotency_key:
            return await call_next(request)

        request_body = await _buffer_body_for_downstream(request)
        fingerprint = self._fingerprint(request.method, request.url.path, request_body)

        cached = self._store.get(idempotency_key, request.url.path)
        if cached:
            if cached.fingerprint != fingerprint:
                return JSONResponse(
                    status_code=409,
                    content={
                        "error_code": "IDEMPOTENCY_KEY_REUSED",
                        "message": "Idempotency key was reused with a different payload",
                    },
                )
            response = Response(
                content=cached.body,
                status_code=cached.status_code,
                media_type=cached.media_type,
            )
            for header, value in cached.headers.items():
                response.headers[header] = value
            return response

        response = await call_next(request)
        materialized_response, payload = await self._materialize_response(response)

        if materialized_response.status_code < 500:
            self._store.set(
                idempotency_key,
                request.url.path,
                fingerprint=fingerprint,
                status_code=materialized_response.status_code,
                headers=dict(materialized_response.headers),
                media_type=materialized_response.media_type,
                body=payload,
            )
        return materialized_response

    def _fingerprint(self, method: str, path: str, body: bytes) -> str:
        digest = hashlib.sha256()
        digest.update(method.encode("utf-8"))
        digest.update(path.encode("utf-8"))
        digest.update(body)
        return digest.hexdigest()

    async def _materialize_response(self, response: Response) -> tuple[Response, bytes]:
        if isinstance(response, StreamingResponse):
            chunks = []
            async for chunk in response.body_iterator:
                chunks.append(chunk)
            payload = b"".join(
                item if isinstance(item, bytes) else str(item).encode("utf-8") for item in chunks
            )

            replay = Response(
                content=payload,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )
            return replay, payload

        payload = getattr(response, "body", b"")
        if payload is None:
            payload = b""
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        return response, payload
