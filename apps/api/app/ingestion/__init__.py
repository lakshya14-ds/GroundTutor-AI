"""Source ingestion: PDF pages, pasted notes, and public web articles."""

from app.ingestion.fetch import FetchedPage, FetchLimits, fetch_html, fetch_html_sync
from app.ingestion.models import (
    PASTE_FALLBACK,
    IngestionChunk,
    IngestionError,
    IngestionResult,
)
from app.ingestion.notes import extract_notes
from app.ingestion.pdf import extract_pdf
from app.ingestion.service import (
    ingest_fetched_page,
    ingest_notes_text,
    ingest_pdf_bytes,
    ingest_url,
    to_chunk_rows,
)
from app.ingestion.web import extract_article

__all__ = [
    "PASTE_FALLBACK",
    "FetchLimits",
    "FetchedPage",
    "IngestionChunk",
    "IngestionError",
    "IngestionResult",
    "extract_article",
    "extract_notes",
    "extract_pdf",
    "fetch_html",
    "fetch_html_sync",
    "ingest_fetched_page",
    "ingest_notes_text",
    "ingest_pdf_bytes",
    "ingest_url",
    "to_chunk_rows",
]
