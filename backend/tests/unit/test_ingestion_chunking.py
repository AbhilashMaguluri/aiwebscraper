from app.application.services.ingestion_service import IngestionService
from app.core.config import Settings
from app.domain.entities import CrawledPage


class DummyDependency:
    pass


def build_service() -> IngestionService:
    settings = Settings(chunk_size=12, chunk_overlap=4)
    return IngestionService(
        settings=settings,
        repository=DummyDependency(),
        scraper=DummyDependency(),
        embedder=DummyDependency(),
        vector_store=DummyDependency(),
    )


def test_chunk_builder_handles_empty_content():
    service = build_service()
    chunks = service._build_chunks(
        ingestion_id="ing_test",
        pages=[CrawledPage(url="https://example.com", title="x", text="")],
    )
    assert chunks == []


def test_chunk_builder_generates_multiple_chunks_for_large_text():
    service = build_service()
    text = "abcdefghijklmnopqrstuvwxyz" * 2

    chunks = service._build_chunks(
        ingestion_id="ing_test",
        pages=[CrawledPage(url="https://example.com", title="x", text=text)],
    )

    assert len(chunks) > 1
    assert all(chunk.ingestion_id == "ing_test" for chunk in chunks)
    assert chunks[0].chunk_id != chunks[1].chunk_id
