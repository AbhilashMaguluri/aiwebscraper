from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


client = TestClient(app)


def test_ingestion_rejects_private_url():
    settings = get_settings()
    original_env = settings.env
    try:
        settings.env = "production"
        response = client.post(
            "/api/v1/ingestions",
            json={"url": "http://127.0.0.1", "max_pages": 2, "max_depth": 1},
        )
    finally:
        settings.env = original_env

    assert response.status_code == 422


def test_ingestion_accepts_private_url_in_development():
    settings = get_settings()
    original_env = settings.env
    try:
        settings.env = "development"
        response = client.post(
            "/api/v1/ingestions",
            json={"url": "http://127.0.0.1", "max_pages": 2, "max_depth": 1},
            headers={"Idempotency-Key": "dev-private-url-check"},
        )
    finally:
        settings.env = original_env

    assert response.status_code == 202
    payload = response.json()
    assert "ingestion_id" in payload


def test_ingestion_with_idempotency_key_keeps_body_available():
    response = client.post(
        "/api/v1/ingestions",
        json={"url": "https://example.com", "max_pages": 2, "max_depth": 1},
        headers={"Idempotency-Key": "body-replay-check"},
    )

    assert response.status_code == 202
    payload = response.json()
    assert "ingestion_id" in payload


def test_chat_requires_existing_ingestion():
    response = client.post(
        "/api/v1/chat",
        json={
            "ingestion_id": "ing_non_existing",
            "question": "What is this site about?",
            "top_k": 3,
        },
    )
    assert response.status_code == 404


def test_payload_too_large_is_blocked():
    response = client.post(
        "/api/v1/chat",
        json={
            "ingestion_id": "ing_non_existing",
            "question": "x" * 1_200_000,
            "top_k": 3,
        },
    )
    assert response.status_code == 413
