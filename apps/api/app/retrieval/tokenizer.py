"""Pinned E5 tokenizer loading for chunking and encoding (cached per process)."""

from __future__ import annotations

import ctypes
import gc
import sys
from pathlib import Path

from tokenizers import Tokenizer

from app.retrieval.e5_artifacts import artifacts_dir, verify_artifacts

_tokenizers: dict[str, Tokenizer] = {}


def trim_heap() -> None:
    """Collect Python objects and ask glibc on Linux to release free heap pages."""
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except OSError:
            return


def load_tokenizer(tokenizer_path: Path) -> Tokenizer:
    """Load one tokenizer file, cached per process."""
    key = str(tokenizer_path)
    tokenizer = _tokenizers.get(key)
    if tokenizer is None:
        tokenizer = Tokenizer.from_file(key)
        _tokenizers[key] = tokenizer
    return tokenizer


def release_tokenizers() -> None:
    """Release cached Rust tokenizer tables (~250 MB RSS) and trim the heap."""
    if _tokenizers:
        _tokenizers.clear()
        trim_heap()


class E5WindowTokenizer:
    """Real E5 tokenizer spans for retrieval chunking."""

    def __init__(self, *, directory: Path | None = None) -> None:
        self.directory = verify_artifacts(directory or artifacts_dir())
        # Touch the tokenizer path eagerly to preserve fast missing-file validation
        # without pinning a strong instance reference when memory is later trimmed.
        _ = load_tokenizer(self.directory / "tokenizer.json")

    @property
    def tokenizer(self) -> Tokenizer:
        """Return the cached tokenizer, reloading transparently if released."""
        return load_tokenizer(self.directory / "tokenizer.json")

    def token_spans(self, text: str) -> list[tuple[int, int]]:
        """Return one ``(char_start, char_end)`` span per source token."""
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        return self.tokenizer.encode(text, add_special_tokens=False).offsets
