from __future__ import annotations

import re
from itertools import islice
from typing import List

SENTENCE_RE = re.compile(r"(?<=[.!?]) +")


def split_into_nuggets(text: str, max_tokens: int = 128) -> List[str]:
    """Split raw text into semantically coherent nuggets."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return []
    limit = max(1, max_tokens)
    nuggets: List[str] = []
    current: List[str] = []
    tokens = 0
    for sentence in SENTENCE_RE.split(cleaned):
        words = re.finditer(r"\S+", sentence)
        while group := list(islice(words, limit)):
            if current and tokens + len(group) > limit:
                nuggets.append(" ".join(current))
                current = []
                tokens = 0
            # Slice the source so newlines and indentation within a passage survive.
            current.append(sentence[group[0].start() : group[-1].end()])
            tokens += len(group)
    if current:
        nuggets.append(" ".join(current))
    return nuggets


def chunk_text(text: str, max_tokens: int = 128) -> List[str]:
    """Public wrapper used by both RAG ingestion and thread generation."""
    return split_into_nuggets(text, max_tokens=max_tokens)
