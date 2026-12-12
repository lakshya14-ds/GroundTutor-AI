"""Deterministic tokenizer windows over ingestion units.

Each :class:`~app.ingestion.models.IngestionChunk` is windowed independently:
PDF pages never join, and notes/article paragraphs keep one stable paragraph
citation per window. Full windows hold ``WINDOW_TOKENS`` source tokens with a
``WINDOW_OVERLAP``-token overlap (stride 450); short units and final tails are
preserved as shorter windows, never padded or dropped.

Ingestion may already have split a long unit into several chunks sharing one
locator. Those pieces are *not* reassembled here: the joint separator was
dropped at ingestion time and must never be guessed, so every piece is
windowed on its own verified canonical span.

Each window stores a verbatim slice of its unit's canonical content. Character
offsets come from tokenizer spans, are adjusted for edge trimming, and are
verified against the unit text, so Unicode, punctuation, whitespace, and
English/Hindi quotes round-trip exactly. Ordinals are dense per document in
unit order, then window order.

Citation IDs are deterministic UUIDv5 values over document, ordinal, and the
SHA-256 of the window content. Identical reprocessing preserves IDs; changed
text at an ordinal yields a new ID, so old topic evidence can never silently
point at different content.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from app.ingestion.models import IngestionChunk
from app.retrieval.errors import RetrievalError

WINDOW_TOKENS = 500
WINDOW_OVERLAP = 50
WINDOW_STRIDE = WINDOW_TOKENS - WINDOW_OVERLAP
E5_INPUT_LIMIT = 512

CHUNK_NAMESPACE = uuid5(NAMESPACE_URL, "groundtutor.ai/retrieval-chunk/v1")


class WindowTokenizer(Protocol):
    """Minimal tokenizer surface the chunker needs."""

    def token_spans(self, text: str) -> list[tuple[int, int]]:
        """Return one ``(char_start, char_end)`` span per source token."""
        ...


@dataclass(frozen=True)
class RetrievalWindow:
    """One citable retrieval window with verified provenance."""

    ordinal: int
    content: str
    page_number: int | None
    paragraph_number: int | None
    unit_ordinal: int
    char_start: int
    char_end: int
    token_start: int
    token_end: int
    token_count: int

    def __post_init__(self) -> None:
        if self.ordinal < 0 or self.unit_ordinal < 0:
            raise ValueError("ordinals must be non-negative")
        if not self.content or not self.content.strip():
            raise ValueError("content must hold non-whitespace text")
        if self.page_number is None and self.paragraph_number is None:
            raise ValueError("at least one locator is required")
        if not 0 <= self.char_start < self.char_end:
            raise ValueError("character offsets must be a non-empty span")
        if not 0 <= self.token_start < self.token_end:
            raise ValueError("token offsets must be a non-empty span")
        if self.token_count != self.token_end - self.token_start:
            raise ValueError("token_count must match the token span")


def stable_chunk_id(document_id: UUID, ordinal: int, content: str) -> UUID:
    """Return the deterministic citation ID for one window."""
    if not isinstance(document_id, UUID):
        raise TypeError("document_id must be a UUID")
    digest = sha256(content.encode("utf-8")).hexdigest()
    return uuid5(CHUNK_NAMESPACE, f"{document_id}:{ordinal}:{digest}")


def _window_span(
    unit: IngestionChunk, spans: list[tuple[int, int]], start: int, end: int
) -> tuple[str, int, int]:
    raw_start, raw_end = spans[start][0], spans[end - 1][1]
    if not 0 <= raw_start < raw_end <= len(unit.content):
        raise RetrievalError(
            "chunk_span_invalid", "A text window could not be located. Try again."
        )
    raw = unit.content[raw_start:raw_end]
    stripped = raw.strip()
    if not stripped:
        raise RetrievalError("chunk_empty", "A text window held no citable text. Try again.")
    leading = len(raw) - len(raw.lstrip())
    trailing = len(raw) - len(raw.rstrip())
    char_start, char_end = raw_start + leading, raw_end - trailing
    if char_start >= char_end or unit.content[char_start:char_end] != stripped:
        raise RetrievalError(
            "chunk_span_invalid", "A text window could not be located. Try again."
        )
    return stripped, char_start, char_end


def build_windows(
    units: list[IngestionChunk],
    tokenizer: WindowTokenizer,
    *,
    window_tokens: int = WINDOW_TOKENS,
    overlap: int = WINDOW_OVERLAP,
) -> list[RetrievalWindow]:
    """Split ingestion units into retrieval windows.

    Every unit yields at least one window; units are never joined. Token
    counts exclude the E5 passage prefix and special tokens, which the encoder
    counts separately against the 512-token input limit.
    """
    if window_tokens < 1:
        raise ValueError("window_tokens must be positive")
    if not 0 <= overlap < window_tokens:
        raise ValueError("overlap must be in [0, window_tokens)")
    if not units:
        raise ValueError("at least one ingestion unit is required")
    stride = window_tokens - overlap
    windows: list[RetrievalWindow] = []
    for unit in units:
        spans = tokenizer.token_spans(unit.content)
        if not spans:
            raise RetrievalError(
                "chunk_empty", "A source unit held no citable text. Try again."
            )
        start = 0
        while True:
            end = min(start + window_tokens, len(spans))
            content, char_start, char_end = _window_span(unit, spans, start, end)
            windows.append(
                RetrievalWindow(
                    ordinal=len(windows),
                    content=content,
                    page_number=unit.page_number,
                    paragraph_number=unit.paragraph_number,
                    unit_ordinal=unit.ordinal,
                    char_start=char_start,
                    char_end=char_end,
                    token_start=start,
                    token_end=end,
                    token_count=end - start,
                )
            )
            if end == len(spans):
                break
            start += stride
    return windows
