"""Typed retrieval failures with safe public messages."""

from __future__ import annotations

from typing import Literal

ErrorCode = Literal[
    "chunk_empty",
    "chunk_span_invalid",
    "text_too_long",
    "query_empty",
    "query_too_long",
    "embedding_invalid",
    "model_unavailable",
    "topic_invalid",
    "topic_failed",
    "topic_unavailable",
    "indexing_aborted",
]


class RetrievalError(Exception):
    """Typed retrieval failure with a safe public message.

    ``str(error)`` is always safe to show the learner: it never contains
    source text, queries, embeddings, credentials, or upstream bodies.
    """

    def __init__(self, code: ErrorCode, public_message: str) -> None:
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message
