from __future__ import annotations

from functools import lru_cache
import json
import logging
import os
from typing import Any, Literal, get_origin

from pydantic import Field, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


logger = logging.getLogger(__name__)


def _default_list(field: FieldInfo) -> list[str]:
    default = field.get_default(call_default_factory=True)
    if not isinstance(default, list):
        return []
    cleaned = [str(item).strip() for item in default if str(item).strip()]
    return cleaned


def _default_dict(field: FieldInfo) -> dict[str, Any]:
    default = field.get_default(call_default_factory=True)
    if not isinstance(default, dict):
        return {}
    return {str(key): value for key, value in default.items()}


def _is_list_field(field: FieldInfo) -> bool:
    annotation = field.annotation
    return annotation is list or get_origin(annotation) is list


def _is_dict_field(field: FieldInfo) -> bool:
    annotation = field.annotation
    return annotation is dict or get_origin(annotation) is dict


def _parse_string_list(
    value: Any,
    *,
    field_name: str,
    default: list[str] | None = None,
) -> list[str]:
    fallback = [] if default is None else list(default)

    if value is None:
        return fallback

    if isinstance(value, list):
        parsed_items = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return fallback

        if raw.startswith("[") and raw.endswith("]"):
            try:
                # Safely replace single quotes with double quotes for valid JSON
                json_str = raw.replace("'", '"')
                decoded = json.loads(json_str)
                if isinstance(decoded, list):
                    parsed_items = decoded
                elif isinstance(decoded, str):
                    parsed_items = [decoded]
                else:
                    logger.warning(
                        "settings_list_parse_fallback",
                        extra={"field_name": field_name, "reason": "json_value_not_list"},
                    )
                    return fallback
            except json.JSONDecodeError:
                inner = raw[1:-1].strip()
                parsed_items = [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]
        else:
            # Fallback to comma-separated
            parsed_items = [item.strip().strip("'\"") for item in raw.split(",") if item.strip()]
    else:
        logger.warning(
            "settings_list_parse_fallback",
            extra={"field_name": field_name, "reason": "unsupported_value_type"},
        )
        return fallback

    cleaned = [str(item).strip() for item in parsed_items if str(item).strip()]
    return cleaned if cleaned else fallback


def _parse_string_dict(
    value: Any,
    *,
    field_name: str,
    default: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fallback = dict(default or {})

    if value is None:
        return fallback

    if isinstance(value, dict):
        return {str(key): item for key, item in value.items()}

    if not isinstance(value, str):
        logger.warning(
            "settings_dict_parse_fallback",
            extra={"field_name": field_name, "reason": "unsupported_value_type"},
        )
        return fallback

    raw = value.strip()
    if not raw:
        return fallback

    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning(
            "settings_dict_parse_fallback",
            extra={"field_name": field_name, "reason": "invalid_json"},
        )
        return fallback

    if not isinstance(decoded, dict):
        logger.warning(
            "settings_dict_parse_fallback",
            extra={"field_name": field_name, "reason": "json_value_not_dict"},
        )
        return fallback

    return {str(key): item for key, item in decoded.items()}


def _coerce_collection_field(field_name: str, field: FieldInfo, value: Any) -> Any:
    if _is_list_field(field):
        return _parse_string_list(
            value,
            field_name=field_name,
            default=_default_list(field),
        )

    if _is_dict_field(field):
        return _parse_string_dict(
            value,
            field_name=field_name,
            default=_default_dict(field),
        )

    return value


class _LenientListEnvSource(EnvSettingsSource):
    def prepare_field_value(
        self,
        field_name: str,
        field: FieldInfo,
        value: Any,
        value_is_complex: bool,
    ) -> Any:
        coerced = _coerce_collection_field(field_name, field, value)
        if coerced is not value:
            return coerced
        return super().prepare_field_value(field_name, field, value, value_is_complex)


class _LenientListDotEnvSource(DotEnvSettingsSource):
    def prepare_field_value(
        self,
        field_name: str,
        field: FieldInfo,
        value: Any,
        value_is_complex: bool,
    ) -> Any:
        coerced = _coerce_collection_field(field_name, field, value)
        if coerced is not value:
            return coerced
        return super().prepare_field_value(field_name, field, value, value_is_complex)


class Settings(BaseSettings):
    app_name: str = "AI Website Knowledge Chatbot API"
    env: Literal["development", "staging", "production"] = "development"
    host: str = "0.0.0.0"
    port: int = 8000
    api_prefix: str = "/api/v1"

    log_level: str = "INFO"
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    require_api_key: bool = False
    api_keys: list[str] = Field(default_factory=list)

    rate_limit_per_minute: int = 120
    max_request_body_bytes: int = 1_048_576
    idempotency_ttl_seconds: int = 3600

    max_url_length: int = 2048
    max_pages_per_ingestion: int = 50
    max_depth_per_ingestion: int = 3
    ingestion_worker_concurrency: int = 4

    crawl_timeout_seconds: float = 30.0
    crawl_max_concurrency: int = 8
    crawl_user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    crawl_max_retries: int = 2

    enable_playwright: bool = True
    playwright_timeout_ms: int = 30000
    playwright_wait_after_load_ms: int = 2000
    js_content_threshold: int = 200
    skip_binary_content_types: list[str] = Field(
        default_factory=lambda: [
            "application/pdf",
            "image/",
            "video/",
            "audio/",
            "application/zip",
            "application/octet-stream",
        ]
    )

    chunk_size: int = 1000
    chunk_overlap: int = 150

    embeddings_model_name: str = "BAAI/bge-small-en-v1.5"
    embedding_batch_size: int = 32

    reranker_model_name: str = "BAAI/bge-reranker-base"

    # Backward-compatible names kept for existing .env files.
    enable_js_rendering: bool = True
    js_render_timeout_seconds: int = 30
    playwright_headless: bool = True

    vector_store_path: str = "data/vector_store"
    metadata_db_path: str = "data/metadata.db"

    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"

    together_api_key: str | None = None
    together_model: str = "meta-llama/Llama-3.3-70B-Instruct-Turbo"

    llm_timeout_seconds: float = 20.0
    llm_max_retries: int = 2
    llm_temperature: float = 0.1
    llm_max_tokens: int = 700

    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_recovery_seconds: int = 45

    cache_ttl_seconds: int = 600
    redis_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            _LenientListEnvSource(settings_cls),
            _LenientListDotEnvSource(settings_cls),
            file_secret_settings,
        )

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def parse_allowed_origins(cls, value: Any) -> list[str]:
        return _parse_string_list(
            value,
            field_name="allowed_origins",
            default=["http://localhost:5173"],
        )

    @field_validator("api_keys", mode="before")
    @classmethod
    def parse_api_keys(cls, value: Any) -> list[str]:
        return _parse_string_list(value, field_name="api_keys", default=[])

    @field_validator("skip_binary_content_types", mode="before")
    @classmethod
    def parse_skip_binary_content_types(cls, value: Any) -> list[str]:
        return _parse_string_list(
            value,
            field_name="skip_binary_content_types",
            default=[
                "application/pdf",
                "image/",
                "video/",
                "audio/",
                "application/zip",
                "application/octet-stream",
            ],
        )

    @field_validator("groq_api_key", "together_api_key", "redis_url", mode="before")
    @classmethod
    def parse_optional_secrets(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def safe_log_dict(self) -> dict[str, Any]:
        return {
            "env": self.env,
            "host": self.host,
            "port": self.port,
            "api_prefix": self.api_prefix,
            "log_level": self.log_level,
            "allowed_origins": self.allowed_origins,
            "require_api_key": self.require_api_key,
            "api_keys_count": len(self.api_keys),
            "max_request_body_bytes": self.max_request_body_bytes,
            "enable_playwright": self.enable_playwright,
            "js_content_threshold": self.js_content_threshold,
            "vector_store_path": self.vector_store_path,
            "metadata_db_path": self.metadata_db_path,
            "redis_configured": bool(self.redis_url),
            "groq_configured": bool(self.groq_api_key),
            "together_configured": bool(self.together_api_key),
        }


def _settings_env_snapshot() -> dict[str, str | None]:
    return {
        "ENV": os.getenv("ENV"),
        "ALLOWED_ORIGINS": os.getenv("ALLOWED_ORIGINS"),
        "API_KEYS": os.getenv("API_KEYS"),
        "REQUIRE_API_KEY": os.getenv("REQUIRE_API_KEY"),
        "LOG_LEVEL": os.getenv("LOG_LEVEL"),
        "REDIS_URL": os.getenv("REDIS_URL"),
    }


@lru_cache
def get_settings() -> Settings:
    logger.debug("settings_env_inputs", extra={"env_inputs": _settings_env_snapshot()})
    settings = Settings()
    logger.info("settings_loaded", extra={"settings": settings.safe_log_dict()})
    return settings
