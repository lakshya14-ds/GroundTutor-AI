"""Pasted-notes extractor with deterministic paragraph numbering."""

from __future__ import annotations

from app.ingestion.models import IngestionChunk, IngestionError, IngestionResult
from app.ingestion.normalize import (
    MAX_CHUNK_CHARS,
    canonicalize,
    split_long_unit,
    split_paragraphs,
)

MAX_NOTES_CHARS = 100_000


def extract_notes(
    text: str,
    *,
    max_chars: int = MAX_NOTES_CHARS,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
) -> IngestionResult:
    """Extract ordered paragraph chunks from pasted notes.

    Blank-line boundaries (including whitespace-only separator lines) delimit
    paragraphs; wrapped single newlines stay inside one paragraph. Nonempty
    paragraphs are numbered from 1, in order. Unicode, case, and punctuation
    are preserved, so English, Hindi, and mixed-script notes pass through.
    """
    if not isinstance(text, str):
        raise TypeError("notes must be text")
    if max_chars < 1 or max_chunk_chars < 1:
        raise ValueError("limits must be positive")
    canonical = canonicalize(text)
    if not canonical:
        raise IngestionError("text_empty", "No readable text was found. Paste study notes first.")
    if len(canonical) > max_chars:
        raise IngestionError(
            "text_too_large",
            "These notes are too long to import. Shorten them and try again.",
        )
    chunks: list[IngestionChunk] = []
    for paragraph_number, paragraph in enumerate(split_paragraphs(canonical), 1):
        for piece in split_long_unit(paragraph, max_chunk_chars):
            chunks.append(
                IngestionChunk(
                    ordinal=len(chunks), content=piece, paragraph_number=paragraph_number
                )
            )
    if not chunks:
        raise IngestionError("text_empty", "No readable text was found. Paste study notes first.")
    return IngestionResult(kind="text", chunks=tuple(chunks))
