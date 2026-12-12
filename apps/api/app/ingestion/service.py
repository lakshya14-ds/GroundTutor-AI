"""Callable ingestion service: the trusted extraction entry point.

The preparation worker passes an already-authorized source to these functions.
Extraction carries no learner identity. The indexing worker binds ownership
when storing the resulting chunks.
"""

from __future__ import annotations

from uuid import UUID

from app.ingestion.fetch import FetchedPage, FetchLimits, fetch_html
from app.ingestion.models import IngestionResult
from app.ingestion.notes import extract_notes
from app.ingestion.pdf import extract_pdf
from app.ingestion.web import extract_article


def ingest_pdf_bytes(data: bytes | bytearray, **overrides: int) -> IngestionResult:
    """Extract chunk records from PDF bytes."""
    return extract_pdf(data, **overrides)


def ingest_notes_text(text: str, **overrides: int) -> IngestionResult:
    """Extract chunk records from pasted notes."""
    return extract_notes(text, **overrides)


def ingest_fetched_page(page: FetchedPage, **overrides: int) -> IngestionResult:
    """Extract chunk records from an already-fetched page, keeping provenance."""
    return extract_article(
        page.html, source_url=page.source_url, fetched_url=page.final_url, **overrides
    )


async def ingest_url(
    raw_url: str, *, limits: FetchLimits | None = None, **overrides: int
) -> IngestionResult:
    """Fetch a public page through the safe fetcher and extract chunk records."""
    page = await fetch_html(raw_url, limits=limits)
    return ingest_fetched_page(page, **overrides)


def to_chunk_rows(
    result: IngestionResult, *, document_id: UUID, owner_id: UUID
) -> list[dict]:
    """Shape a result into ``public.chunks`` rows for trusted persistence.

    ``document_id`` and ``owner_id`` must come from the trusted context as
    ``UUID`` values. Embeddings stay unset for the hours 5-8 milestone.
    """
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    return [
        {
            "document_id": str(document_id),
            "owner_id": str(owner_id),
            "ordinal": chunk.ordinal,
            "page_number": chunk.page_number,
            "paragraph_number": chunk.paragraph_number,
            "content": chunk.content,
        }
        for chunk in result.chunks
    ]
