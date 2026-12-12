"""Pinned E5 tokenizer loading for chunking and encoding (cached per process)."""

from __future__ import annotations

from pathlib import Path

from tokenizers import Tokenizer

from app.retrieval.e5_artifacts import artifacts_dir, verify_artifacts

_tokenizers: dict[str, Tokenizer] = {}


def load_tokenizer(tokenizer_path: Path) -> Tokenizer:
    """Load one tokenizer file, cached per process."""
    key = str(tokenizer_path)
    tokenizer = _tokenizers.get(key)
    if tokenizer is None:
        tokenizer = Tokenizer.from_file(key)
        _tokenizers[key] = tokenizer
    return tokenizer


class E5WindowTokenizer:
    """Real E5 tokenizer spans for retrieval chunking."""

    def __init__(self, *, directory: Path | None = None) -> None:
        self.directory = verify_artifacts(directory or artifacts_dir())
        self.tokenizer = load_tokenizer(self.directory / "tokenizer.json")

    def token_spans(self, text: str) -> list[tuple[int, int]]:
        """Return one ``(char_start, char_end)`` span per source token."""
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        return self.tokenizer.encode(text, add_special_tokens=False).offsets
