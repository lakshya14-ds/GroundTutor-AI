"""E5 passage/query encoders: deterministic tests plus real ONNX inference.

The ONNX encoder follows the pinned graph's actual contract: the graph takes
``input_ids``/``attention_mask``/``token_type_ids`` and returns token states
(``last_hidden_state``), so attention-mask mean pooling and L2 normalization
happen once in Python. Passages are encoded with ``passage: `` and queries
with ``query: ``; prefixes live in the model input only and are never stored.
Every input counts prefix plus special tokens against the 512-token limit, and
over-long inputs raise instead of truncating silently.
"""

from __future__ import annotations

import math
import re
from hashlib import sha256
from pathlib import Path
from typing import Protocol

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.retrieval.chunking import E5_INPUT_LIMIT
from app.retrieval.e5_artifacts import (
    QUANTIZED_FILENAME,
    artifacts_dir,
    model_filename,
    verify_artifacts,
)
from app.retrieval.errors import RetrievalError
from app.retrieval.tokenizer import load_tokenizer as _load_tokenizer

E5_DIMS = 384
E5_PASSAGE_PREFIX = "passage: "
E5_QUERY_PREFIX = "query: "
MAX_QUERY_TOKENS = 128
EMBED_BATCH_SIZE = 16
_NORM_TOLERANCE = 1e-3

_WORD = re.compile(r"\w+")


class PassageEncoder(Protocol):
    """Raw-text in, validated 384-d vectors out, input order preserved."""

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class TestEncoder:
    """Deterministic offline encoder for tests without model weights.

    Hashed lexical vectors: same-script tokens collide, so English retrieval
    behaves and Hindi-to-English matching does not. A mocked encoder never
    satisfies the cross-lingual gate; that needs the real ONNX weights.
    """

    def __init__(self, dims: int = E5_DIMS) -> None:
        if dims < 1:
            raise ValueError("dims must be positive")
        self.dims = dims

    def _vector(self, text: str, *, query: bool) -> list[float]:
        if not isinstance(text, str) or not text.strip():
            if query:
                raise RetrievalError("query_empty", "Search text must not be empty.")
            raise RetrievalError("chunk_empty", "Empty text cannot be embedded.")
        tokens = _WORD.findall(text.casefold())
        if not tokens:
            if query:
                raise RetrievalError("query_empty", "Search text must not be empty.")
            raise RetrievalError("chunk_empty", "Empty text cannot be embedded.")
        if query and len(tokens) > MAX_QUERY_TOKENS:
            raise RetrievalError(
                "query_too_long", "Search text is too long. Shorten it and retry."
            )
        vector = [0.0] * self.dims
        for token in tokens:
            digest = sha256(token.encode("utf-8")).digest()
            for slot in range(4):
                index = int.from_bytes(digest[slot * 4 : slot * 4 + 4], "big") % self.dims
                vector[index] += 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text, query=False) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text, query=True)


_sessions: dict[str, ort.InferenceSession] = {}


def _load_session(model_path: Path) -> ort.InferenceSession:
    key = str(model_path)
    session = _sessions.get(key)
    if session is None:
        options = ort.SessionOptions()
        options.log_severity_level = 3
        if model_path.name == QUANTIZED_FILENAME:
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            options.enable_cpu_mem_arena = False
        try:
            session = ort.InferenceSession(
                str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
            )
        except Exception:  # noqa: BLE001 - onnxruntime native errors inherit Exception directly
            raise RetrievalError(
                "model_unavailable",
                "Embedding weights could not be loaded on this CPU. "
                "Check the AVX2 requirement and re-provision.",
            ) from None
        _sessions[key] = session
    return session


class E5OnnxEncoder:
    """Real multilingual E5 Small encoder over pinned ONNX weights."""

    def __init__(
        self,
        *,
        directory: Path | None = None,
        batch_size: int | None = None,
    ) -> None:
        model = model_filename()
        if batch_size is None:
            # Dynamic quantization uses a shared activation range for a batch.
            batch_size = 1 if model == QUANTIZED_FILENAME else EMBED_BATCH_SIZE
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.directory = verify_artifacts(directory or artifacts_dir())
        self.model_path = self.directory / model
        self.batch_size = batch_size
        self._session: ort.InferenceSession | None = None
        self._tokenizer: Tokenizer | None = None
        self._pooled_in_graph: bool | None = None

    @property
    def session(self) -> ort.InferenceSession:
        """Load the ONNX session once per process."""
        if self._session is None:
            session = _load_session(self.model_path)
            outputs = session.get_outputs()
            if len(outputs) != 1:
                raise RetrievalError(
                    "embedding_invalid", "Embedding weights have an unexpected graph."
                )
            shape = outputs[0].shape
            if len(shape) == 3 and shape[2] == E5_DIMS:
                self._pooled_in_graph = False
            elif len(shape) == 2 and shape[1] == E5_DIMS:
                self._pooled_in_graph = True
            else:
                raise RetrievalError(
                    "embedding_invalid", "Embedding weights have an unexpected graph."
                )
            self._session = session
        return self._session

    @property
    def tokenizer(self) -> Tokenizer:
        """Load the pinned matching tokenizer once per process."""
        if self._tokenizer is None:
            self._tokenizer = _load_tokenizer(self.directory / "tokenizer.json")
        return self._tokenizer

    def pooled_in_graph(self) -> bool:
        """Report whether the graph already includes pooling (it does not)."""
        _ = self.session
        assert self._pooled_in_graph is not None
        return self._pooled_in_graph

    def _prepare(self, text: str, *, query: bool) -> list[int]:
        if not isinstance(text, str) or not text.strip():
            if query:
                raise RetrievalError("query_empty", "Search text must not be empty.")
            raise RetrievalError("chunk_empty", "Empty text cannot be embedded.")
        if query:
            probe = self.tokenizer.encode(text, add_special_tokens=False)
            if not probe.ids:
                raise RetrievalError("query_empty", "Search text must not be empty.")
            if len(probe.ids) > MAX_QUERY_TOKENS:
                raise RetrievalError(
                    "query_too_long", "Search text is too long. Shorten it and retry."
                )
        prefix = E5_QUERY_PREFIX if query else E5_PASSAGE_PREFIX
        encoding = self.tokenizer.encode(prefix + text, add_special_tokens=True)
        if len(encoding.ids) > E5_INPUT_LIMIT:
            if query:
                raise RetrievalError(
                    "query_too_long", "Search text is too long. Shorten it and retry."
                )
            raise RetrievalError(
                "text_too_long", "A stored passage exceeds the embedding limit."
            )
        return encoding.ids

    def _run(self, batch: list[list[int]]) -> list[list[float]]:
        width = max(len(ids) for ids in batch)
        inputs = {
            "input_ids": np.array([ids + [1] * (width - len(ids)) for ids in batch]),
            "attention_mask": np.array(
                [[1] * len(ids) + [0] * (width - len(ids)) for ids in batch]
            ),
            "token_type_ids": np.zeros((len(batch), width), dtype=np.int64),
        }
        available = {entry.name for entry in self.session.get_inputs()}
        feeds = {name: array for name, array in inputs.items() if name in available}
        states = self.session.run(None, feeds)[0]
        if self._pooled_in_graph:
            pooled = np.asarray(states, dtype=np.float64)
        else:
            mask = inputs["attention_mask"][:, :, None].astype(np.float64)
            hidden = np.asarray(states, dtype=np.float64)
            counts = np.maximum(mask.sum(axis=1), 1.0)
            pooled = (hidden * mask).sum(axis=1) / counts
        norms = np.sqrt((pooled * pooled).sum(axis=1, keepdims=True))
        if bool((norms < 1e-9).any()):
            raise RetrievalError(
                "embedding_invalid", "Embedding produced an empty vector."
            )
        normalized = pooled / norms
        if not bool(np.isfinite(normalized).all()):
            raise RetrievalError(
                "embedding_invalid", "Embedding produced an invalid vector."
            )
        check = np.sqrt((normalized * normalized).sum(axis=1))
        if bool((np.abs(check - 1.0) > _NORM_TOLERANCE).any()):
            raise RetrievalError(
                "embedding_invalid", "Embedding produced an invalid vector."
            )
        return normalized.tolist()

    def _encode_all(self, texts: list[str], *, query: bool) -> list[list[float]]:
        if not texts:
            raise ValueError("at least one text is required")
        prepared = [self._prepare(text, query=query) for text in texts]
        vectors: list[list[float]] = []
        for start in range(0, len(prepared), self.batch_size):
            vectors.extend(self._run(prepared[start : start + self.batch_size]))
        return vectors

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        """Embed stored passages with the ``passage: `` prefix, in order."""
        return self._encode_all(list(texts), query=False)

    def embed_query(self, text: str) -> list[float]:
        """Embed one bounded search with the ``query: `` prefix."""
        return self._encode_all([text], query=True)[0]
