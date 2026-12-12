"""Text-based PDF extractor preserving physical page numbers.

Each physical page is extracted independently with ``pypdf`` and numbered
from 1. Blank pages are skipped but keep their numbers, so a blank page never
shifts later citations. Parser work is bounded by input bytes, page count,
and total extracted text.

Compressed PDF resources (FlateDecode and friends) are decompressed by
``pypdf`` during page access; there is no explicit decompression-ratio guard,
so a highly compressible small file can still expand during parsing. The
input-byte, page-count, and extracted-text caps contain the accepted output,
but pathological compression-bomb behavior remains unverified.
"""

from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader

from app.contracts import PDF_LIMIT
from app.ingestion.models import IngestionChunk, IngestionError, IngestionResult
from app.ingestion.normalize import MAX_CHUNK_CHARS, canonicalize, split_long_unit

MAX_PDF_BYTES = PDF_LIMIT
MAX_PDF_PAGES = 500
MAX_PDF_TEXT_CHARS = 500_000


def _page_text(page) -> str:
    """Return one page's canonical text, or "" when the page is unreadable."""
    try:
        return canonicalize(page.extract_text() or "")
    except Exception:  # noqa: BLE001 - broken pages fail in arbitrary ways
        return ""


def read_pages(
    data: bytes | bytearray,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    max_pages: int = MAX_PDF_PAGES,
) -> list[str]:
    """Return canonical text per physical page, "" for blank/unreadable pages.

    Raises the same typed errors as :func:`extract_pdf` for oversized,
    empty, encrypted, malformed, or over-long inputs.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("PDF input must be bytes")
    if max_bytes < 1 or max_pages < 1:
        raise ValueError("limits must be positive")
    raw = bytes(data)
    if len(raw) > max_bytes:
        raise IngestionError(
            "pdf_too_large",
            "This PDF is too large to process. Use a smaller file or paste the text instead.",
        )
    if not raw:
        raise IngestionError(
            "pdf_malformed",
            "This PDF file is empty. Use a text-based PDF or paste the text instead.",
        )
    try:
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:  # noqa: BLE001 - locked PDFs fail in arbitrary ways
                unlocked = 0
            if not unlocked:
                raise IngestionError(
                    "pdf_encrypted",
                    "This PDF is password-protected. "
                    "Use an unlocked text-based PDF or paste the text instead.",
                )
        pages = reader.pages
        page_count = len(pages)
    except IngestionError:
        raise
    except Exception:  # noqa: BLE001 - malformed PDFs fail in arbitrary ways
        raise IngestionError(
            "pdf_malformed",
            "This PDF couldn't be read. It may be corrupted; "
            "use a text-based PDF or paste the text instead.",
        ) from None
    if page_count > max_pages:
        raise IngestionError(
            "pdf_too_many_pages",
            "This PDF has too many pages to process. "
            "Use a smaller file or paste the relevant text instead.",
        )
    return [_page_text(page) for page in pages]


def extract_pdf(
    data: bytes | bytearray,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    max_pages: int = MAX_PDF_PAGES,
    max_text_chars: int = MAX_PDF_TEXT_CHARS,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
) -> IngestionResult:
    """Extract ordered page chunks from PDF bytes.

    Mixed PDFs keep every usable page with its original number. A page whose
    text cannot be extracted is treated as blank; numbering is preserved.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("PDF input must be bytes")
    if max_bytes < 1 or max_pages < 1 or max_text_chars < 1 or max_chunk_chars < 1:
        raise ValueError("limits must be positive")
    pages = read_pages(data, max_bytes=max_bytes, max_pages=max_pages)
    if not pages:
        raise IngestionError(
            "pdf_textless",
            "No readable text was found in this PDF. Paste the text or use a text-based PDF.",
        )
    chunks: list[IngestionChunk] = []
    total_chars = 0
    for page_number, canonical in enumerate(pages, 1):
        if not canonical:
            continue
        if total_chars + len(canonical) > max_text_chars:
            raise IngestionError(
                "pdf_too_large",
                "This PDF holds too much text to process. Paste the relevant sections instead.",
            )
        total_chars += len(canonical)
        for piece in split_long_unit(canonical, max_chunk_chars):
            chunks.append(
                IngestionChunk(ordinal=len(chunks), content=piece, page_number=page_number)
            )
    if not chunks:
        raise IngestionError(
            "pdf_textless",
            "No readable text was found in this PDF. Paste the text or use a text-based PDF.",
        )
    return IngestionResult(kind="pdf", chunks=tuple(chunks))
