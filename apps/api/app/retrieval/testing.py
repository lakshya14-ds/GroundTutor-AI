"""Deterministic offline doubles for retrieval tests and DB scripts."""

from __future__ import annotations

import re

_WORD = re.compile(r"\S+")


class WhitespaceTokenizer:
    """Word spans for offline chunking tests (no model files needed)."""

    def token_spans(self, text: str) -> list[tuple[int, int]]:
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        return [match.span() for match in _WORD.finditer(text)]
