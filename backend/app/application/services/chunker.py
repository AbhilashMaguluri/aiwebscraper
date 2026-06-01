from __future__ import annotations

import re
from typing import List


SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def split_sentences(text: str) -> List[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []

    sentences = [s.strip() for s in SENT_SPLIT.split(text) if s.strip()]
    return sentences if sentences else [text]


def _split_oversized_sentence(sentence: str, max_size: int) -> List[str]:
    sentence = sentence.strip()
    if not sentence:
        return []

    if len(sentence) <= max_size:
        return [sentence]

    words = sentence.split()
    if len(words) <= 1:
        return [sentence[idx : idx + max_size] for idx in range(0, len(sentence), max_size)]

    parts: List[str] = []
    current: List[str] = []
    current_len = 0

    for word in words:
        if len(word) > max_size:
            if current:
                parts.append(" ".join(current))
                current = []
                current_len = 0
            parts.extend(word[idx : idx + max_size] for idx in range(0, len(word), max_size))
            continue

        projected = current_len + (1 if current else 0) + len(word)
        if projected <= max_size:
            current.append(word)
            current_len = projected
            continue

        parts.append(" ".join(current))
        current = [word]
        current_len = len(word)

    if current:
        parts.append(" ".join(current))

    return [p for p in parts if p.strip()]


def chunk_text(
    text: str,
    title: str = "",
    source_url: str = "",
    target_size: int = 800,
    max_size: int = 1200,
    overlap_sentences: int = 2,
) -> List[dict]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    sections = re.split(r"\n(?=#{1,6}\s)", normalized)
    chunks: List[dict] = []

    for section in sections:
        lines = section.split("\n", 1)
        heading = ""
        body = section

        if lines[0].startswith("#"):
            heading = lines[0].lstrip("# ").strip()
            body = lines[1] if len(lines) > 1 else ""

        sentences = split_sentences(body)
        expanded: List[str] = []
        for sentence in sentences:
            expanded.extend(_split_oversized_sentence(sentence, max_size=max_size))

        if not expanded:
            continue

        current: List[str] = []
        current_len = 0
        idx = 0

        while idx < len(expanded):
            sentence = expanded[idx]

            if current_len + len(sentence) > max_size and current:
                prefix = f"{title}\n{heading}\n".strip() + "\n" if (title or heading) else ""
                chunks.append(
                    {
                        "text": prefix + " ".join(current),
                        "source_url": source_url,
                        "heading": heading,
                    }
                )
                current = current[-overlap_sentences:]
                current_len = sum(len(item) for item in current)

            current.append(sentence)
            current_len += len(sentence)

            if current_len >= target_size and idx + 1 < len(expanded):
                prefix = f"{title}\n{heading}\n".strip() + "\n" if (title or heading) else ""
                chunks.append(
                    {
                        "text": prefix + " ".join(current),
                        "source_url": source_url,
                        "heading": heading,
                    }
                )
                current = current[-overlap_sentences:]
                current_len = sum(len(item) for item in current)

            idx += 1

        if current:
            prefix = f"{title}\n{heading}\n".strip() + "\n" if (title or heading) else ""
            chunks.append(
                {
                    "text": prefix + " ".join(current),
                    "source_url": source_url,
                    "heading": heading,
                }
            )

    seen: set[str] = set()
    output: List[dict] = []
    for chunk in chunks:
        key = chunk["text"][:200]
        if key in seen:
            continue
        seen.add(key)
        output.append(chunk)

    return output
