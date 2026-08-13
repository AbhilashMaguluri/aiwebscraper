from app.application.services.chunker import chunk_text


def test_chunk_builder_handles_empty_content():
    chunks = chunk_text(
        text="",
        title="x",
        source_url="https://example.com",
        target_size=12,
        max_size=200,
        overlap_sentences=2,
    )
    assert chunks == []


def test_chunk_builder_generates_multiple_chunks_for_large_text():
    text = " ".join([f"Sentence number {idx} is distinct and provides information." for idx in range(30)])

    chunks = chunk_text(
        text=text,
        title="x",
        source_url="https://example.com",
        target_size=100,
        max_size=200,
        overlap_sentences=1,
    )

    assert len(chunks) > 1
    assert all("text" in chunk and "source_url" in chunk for chunk in chunks)


