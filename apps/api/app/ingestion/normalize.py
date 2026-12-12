"""Conservative canonical text rules shared by every extractor.

Canonicalization normalizes line endings, drops NUL bytes (which PostgreSQL
``text`` columns reject), and trims outer whitespace. It preserves Unicode,
case, punctuation, and meaningful interior line breaks. It never translates,
summarizes, or edits wording, so a later exact quote stays a substring of the
stored canonical content.
"""

from __future__ import annotations

import re

MAX_CHUNK_CHARS = 8000

_BLANK_LINE = re.compile(r"\n(?:[ \t]*\n)+")


def canonicalize(text: str) -> str:
    """Return the canonical form of extracted text."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()


def split_paragraphs(text: str) -> list[str]:
    """Split canonical notes on blank-line boundaries.

    Whitespace-only separator lines count as boundaries. Single newlines are
    wrapped lines inside one paragraph and are preserved.
    """
    canonical = canonicalize(text)
    if not canonical:
        return []
    return [part.strip() for part in _BLANK_LINE.split(canonical) if part.strip()]


def split_lines(text: str) -> list[str]:
    """Split canonical extracted article text into cited lines.

    Trafilatura's ``txt`` output already places each heading, paragraph, list
    item, and table row on its own line, so one nonempty line is one stable
    paragraph citation. Empty lines are dropped.
    """
    canonical = canonicalize(text)
    if not canonical:
        return []
    return [line.strip() for line in canonical.split("\n") if line.strip()]


def split_long_unit(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Deterministically split an over-long page or paragraph.

    Cuts prefer interior newlines so the joint falls between lines, then fall
    back to a hard cut. Every piece keeps the unit's locator at the call site,
    so splits never span two pages. Pieces are outer-trimmed and whitespace-only
    pieces are dropped; all other text is preserved in order. Callers pass
    canonical, nonempty units only.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("unit must contain non-whitespace text")
    if len(text) <= max_chars:
        return [text.strip()]
    pieces: list[str] = []
    rest = text
    while len(rest) > max_chars:
        cut = rest[:max_chars].rfind("\n")
        if cut <= 0:
            piece, rest = rest[:max_chars], rest[max_chars:]
        else:
            piece, rest = rest[:cut], rest[cut + 1 :]
        cleaned = piece.strip()
        if cleaned:
            pieces.append(cleaned)
    tail = rest.strip()
    if tail:
        pieces.append(tail)
    if not pieces:
        raise ValueError("unit produced no citable text")
    return pieces
