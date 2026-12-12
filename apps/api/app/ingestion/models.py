"""Typed ingestion contracts shared by all three extractors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SourceKind = Literal["pdf", "text", "url"]

PASTE_FALLBACK = "Paste the study text instead."

ErrorCode = Literal[
    "pdf_malformed",
    "pdf_encrypted",
    "pdf_textless",
    "pdf_too_large",
    "pdf_too_many_pages",
    "text_empty",
    "text_too_large",
    "url_rejected",
    "url_timeout",
    "url_too_large",
    "url_unsupported",
    "url_upstream",
    "url_unreadable",
]


class IngestionError(Exception):
    """Typed ingestion failure with a safe public message.

    ``str(error)`` is always safe to show the learner: it never contains
    source bytes, URLs, credentials, or upstream response bodies.
    """

    def __init__(self, code: ErrorCode, public_message: str) -> None:
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message


@dataclass(frozen=True)
class IngestionChunk:
    """One ordered, citable unit of canonical source text.

    Exactly one locator family is set: ``page_number`` for PDF pages,
    ``paragraph_number`` for pasted notes and web articles.
    """

    ordinal: int
    content: str
    page_number: int | None = None
    paragraph_number: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ordinal, int) or self.ordinal < 0:
            raise ValueError("ordinal must be a non-negative integer")
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("content must hold non-whitespace text")
        if "\r" in self.content or "\x00" in self.content:
            raise ValueError("content must be newline-normalized without NUL bytes")
        if self.content != self.content.strip():
            raise ValueError("content must be outer-trimmed")
        for name in ("page_number", "paragraph_number"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, int) or value < 1):
                raise ValueError(f"{name} must be a positive integer")
        if self.page_number is None and self.paragraph_number is None:
            raise ValueError("at least one locator is required")


@dataclass(frozen=True)
class IngestionResult:
    """Stable, ordered chunk records for one source, without ownership.

    Ownership and database identity are bound later at the persistence
    boundary from the trusted context, never from request input.
    """

    kind: SourceKind
    chunks: tuple[IngestionChunk, ...]
    source_url: str | None = None
    fetched_url: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("pdf", "text", "url"):
            raise ValueError("kind must be pdf, text, or url")
        chunks = tuple(self.chunks)
        object.__setattr__(self, "chunks", chunks)
        if not chunks:
            raise ValueError("at least one chunk is required")
        for ordinal, chunk in enumerate(chunks):
            if not isinstance(chunk, IngestionChunk):
                raise TypeError("chunks must be IngestionChunk records")
            if chunk.ordinal != ordinal:
                raise ValueError("ordinals must be dense starting at 0")
