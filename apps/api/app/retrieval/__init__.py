"""Scoped retrieval: chunking, embeddings, and hybrid search."""

from app.retrieval.chunking import (
    RetrievalWindow,
    build_windows,
    stable_chunk_id,
)
from app.retrieval.embeddings import (
    E5OnnxEncoder,
    TestEncoder,
)
from app.retrieval.errors import RetrievalError
from app.retrieval.search import (
    FusedRank,
    RetrievalHit,
    hybrid_search,
    lexical_candidates,
    reciprocal_rank_fusion,
    vector_candidates,
)

__all__ = [
    "E5OnnxEncoder",
    "FusedRank",
    "RetrievalError",
    "RetrievalHit",
    "RetrievalWindow",
    "TestEncoder",
    "build_windows",
    "hybrid_search",
    "lexical_candidates",
    "reciprocal_rank_fusion",
    "stable_chunk_id",
    "vector_candidates",
]
