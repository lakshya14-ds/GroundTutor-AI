"""Public-article extractor over already-fetched HTML.

Fetching stays in :mod:`app.ingestion.fetch`; this module passes HTML bytes
or decoded HTML into Trafilatura and turns the extracted main content into
stable paragraph citations. Comments and unrelated navigation are excluded via
extractor settings. Headings and list items each occupy their own line in
Trafilatura ``txt`` output, so the tested rule is one nonempty extracted line
equals one cited paragraph: unrelated blocks never flatten into one citation.
Page scripts never execute and no links or subresources are fetched: only the
given bytes are parsed.
"""

from __future__ import annotations

import trafilatura

from app.ingestion.fetch import MAX_HTML_BYTES
from app.ingestion.models import (
    PASTE_FALLBACK,
    IngestionChunk,
    IngestionError,
    IngestionResult,
)
from app.ingestion.normalize import (
    MAX_CHUNK_CHARS,
    canonicalize,
    split_lines,
    split_long_unit,
)

MAX_ARTICLE_CHARS = 200_000

_EXTRACT_OPTIONS = {
    "output_format": "txt",
    "include_comments": False,
    "include_links": False,
    "include_images": False,
    "include_tables": True,
    "include_formatting": False,
    "favor_precision": False,
    "favor_recall": False,
    "deduplicate": False,
}


def extract_article(
    html: bytes | str,
    *,
    source_url: str | None = None,
    fetched_url: str | None = None,
    max_html_bytes: int = MAX_HTML_BYTES,
    max_text_chars: int = MAX_ARTICLE_CHARS,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
) -> IngestionResult:
    """Extract ordered paragraph chunks from fetched article HTML."""
    if isinstance(html, bytes):
        payload: bytes | str = html
        size = len(html)
    elif isinstance(html, str):
        payload = html
        size = len(html.encode("utf-8"))
    else:
        raise TypeError("HTML input must be bytes or str")
    if max_html_bytes < 1 or max_text_chars < 1 or max_chunk_chars < 1:
        raise ValueError("limits must be positive")
    if size > max_html_bytes:
        raise IngestionError("url_too_large", f"This page is too large to import. {PASTE_FALLBACK}")
    try:
        extracted = trafilatura.extract(payload, **_EXTRACT_OPTIONS)
    except Exception:  # noqa: BLE001 - the parser fails in arbitrary ways; fail closed
        raise IngestionError(
            "url_unreadable", f"This page couldn't be read. {PASTE_FALLBACK}"
        ) from None
    if not extracted or not extracted.strip():
        raise IngestionError(
            "url_unreadable", f"This page couldn't be read. {PASTE_FALLBACK}"
        )
    canonical = canonicalize(extracted)
    if not canonical:
        raise IngestionError(
            "url_unreadable", f"This page couldn't be read. {PASTE_FALLBACK}"
        )
    if len(canonical) > max_text_chars:
        raise IngestionError(
            "url_too_large", f"This page is too large to import. {PASTE_FALLBACK}"
        )
    chunks: list[IngestionChunk] = []
    for paragraph_number, line in enumerate(split_lines(canonical), 1):
        for piece in split_long_unit(line, max_chunk_chars):
            chunks.append(
                IngestionChunk(
                    ordinal=len(chunks), content=piece, paragraph_number=paragraph_number
                )
            )
    if not chunks:
        raise IngestionError(
            "url_unreadable", f"This page couldn't be read. {PASTE_FALLBACK}"
        )
    return IngestionResult(
        kind="url", chunks=tuple(chunks), source_url=source_url, fetched_url=fetched_url
    )
