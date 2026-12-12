"""Scoped lexical plus vector retrieval fused with Reciprocal Rank Fusion.

Both candidate queries filter on the authenticated owner *and* the active
document before ranking, limiting, or fusion, so peer-owned rows and the
learner's own other documents never enter the candidate set. Evidence lookups
apply the same scope. Lexical ranking uses the Unicode-preserving PostgreSQL
``simple`` configuration with ``plainto_tsquery`` (query text can never inject
tsquery syntax) and ``ts_rank_cd``; vector ranking uses pgvector cosine
distance over rows with embeddings present, exact search within the scoped
document set. Fusion sums ``1/(k+rank)`` over one-based ranks with zero for
absent candidates, deduplicates by chunk UUID, breaks ties by UUID ascending,
and returns up to eight hits. A retrieval hit is a candidate for later tutor
phases, not proof that the source answers a question.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from uuid import UUID

from psycopg import Connection

from app.retrieval.embeddings import E5_DIMS, PassageEncoder
from app.retrieval.errors import RetrievalError

LEXICAL_CANDIDATES = 30
VECTOR_CANDIDATES = 30
RRF_K = 60
TOP_HITS = 8


@dataclass(frozen=True)
class FusedRank:
    """One fused candidate with its per-channel one-based ranks."""

    chunk_id: UUID
    score: float
    ranks: tuple[int | None, ...]


@dataclass(frozen=True)
class RetrievalHit:
    """One scoped retrieval hit with canonical text and diagnostics."""

    chunk_id: UUID
    document_id: UUID
    ordinal: int
    page_number: int | None
    paragraph_number: int | None
    content: str
    score: float
    lexical_rank: int | None
    vector_rank: int | None


def reciprocal_rank_fusion(
    rankings: list[list[UUID]], *, k: int = RRF_K, top_n: int = TOP_HITS
) -> list[FusedRank]:
    """Fuse independently ranked candidate lists with RRF."""
    if k < 1:
        raise ValueError("k must be positive")
    if top_n < 1:
        raise ValueError("top_n must be positive")
    scores: dict[UUID, float] = {}
    positions: dict[UUID, list[int | None]] = {}
    for channel, ranking in enumerate(rankings):
        for rank, chunk_id in enumerate(ranking, 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
            positions.setdefault(chunk_id, [None] * len(rankings))[channel] = rank
    fused = [
        FusedRank(chunk_id=chunk_id, score=score, ranks=tuple(positions[chunk_id]))
        for chunk_id, score in scores.items()
    ]
    fused.sort(key=lambda item: (-item.score, str(item.chunk_id)))
    return fused[:top_n]


def _scope(owner_id: UUID, document_id: UUID) -> tuple[UUID, UUID]:
    if not isinstance(owner_id, UUID) or not isinstance(document_id, UUID):
        raise TypeError("owner_id and document_id must be UUIDs from the trusted context")
    return owner_id, document_id


def lexical_candidates(
    conn: Connection,
    *,
    owner_id: UUID,
    document_id: UUID,
    query: str,
    limit: int = LEXICAL_CANDIDATES,
) -> list[tuple[UUID, float]]:
    """Rank scoped chunks lexically; empty queries yield no candidates."""
    if limit < 1:
        raise ValueError("limit must be positive")
    owner_id, document_id = _scope(owner_id, document_id)
    if not isinstance(query, str) or not query.strip():
        return []
    rows = conn.execute(
        """select id, ts_rank_cd(to_tsvector('simple', content),
                                 plainto_tsquery('simple', %s)) as rank
             from public.chunks
            where owner_id = %s and document_id = %s
              and to_tsvector('simple', content) @@ plainto_tsquery('simple', %s)
            order by rank desc, id asc
            limit %s""",
        (query, owner_id, document_id, query, limit),
    ).fetchall()
    return [(row[0], float(row[1])) for row in rows]


def vector_literal(embedding: list[float]) -> str:
    """Format a validated embedding as a pgvector input literal."""
    if len(embedding) != E5_DIMS:
        raise RetrievalError("embedding_invalid", "Embedding has an unexpected shape.")
    try:
        values = [float(value) for value in embedding]
    except (TypeError, ValueError):
        raise RetrievalError("embedding_invalid", "Embedding has an unexpected shape.") from None
    if not all(math.isfinite(value) for value in values):
        raise RetrievalError("embedding_invalid", "Embedding has an unexpected shape.")
    return "[" + ",".join(repr(value) for value in values) + "]"


def vector_candidates(
    conn: Connection,
    *,
    owner_id: UUID,
    document_id: UUID,
    embedding: list[float],
    limit: int = VECTOR_CANDIDATES,
) -> list[tuple[UUID, float]]:
    """Rank scoped embedded chunks by cosine distance (exact search)."""
    if limit < 1:
        raise ValueError("limit must be positive")
    owner_id, document_id = _scope(owner_id, document_id)
    literal = vector_literal(embedding)
    rows = conn.execute(
        """select id, (embedding <=> (%s)::extensions.vector) as distance
             from public.chunks
            where owner_id = %s and document_id = %s and embedding is not null
            order by distance asc, id asc
            limit %s""",
        (literal, owner_id, document_id, limit),
    ).fetchall()
    return [(row[0], float(row[1])) for row in rows]


def fetch_chunks(
    conn: Connection,
    *,
    owner_id: UUID,
    document_id: UUID,
    chunk_ids: list[UUID],
) -> dict[UUID, RetrievalHit]:
    """Fetch scoped evidence rows; silently drops missing or unowned IDs."""
    owner_id, document_id = _scope(owner_id, document_id)
    if not chunk_ids:
        return {}
    rows = conn.execute(
        """select id, document_id, ordinal, page_number, paragraph_number, content
             from public.chunks
            where owner_id = %s and document_id = %s and id = any(%s)""",
        (owner_id, document_id, chunk_ids),
    ).fetchall()
    hits: dict[UUID, RetrievalHit] = {}
    for row in rows:
        hits[row[0]] = RetrievalHit(
            chunk_id=row[0],
            document_id=row[1],
            ordinal=row[2],
            page_number=row[3],
            paragraph_number=row[4],
            content=row[5],
            score=0.0,
            lexical_rank=None,
            vector_rank=None,
        )
    return hits


def hybrid_search(
    conn: Connection,
    encoder: PassageEncoder,
    *,
    owner_id: UUID,
    document_id: UUID,
    query: str,
    lexical_limit: int = LEXICAL_CANDIDATES,
    vector_limit: int = VECTOR_CANDIDATES,
    top_n: int = TOP_HITS,
    rrf_k: int = RRF_K,
) -> list[RetrievalHit]:
    """Run scoped lexical plus vector retrieval and fuse with RRF."""
    if not isinstance(query, str) or not query.strip():
        raise RetrievalError("query_empty", "Search text must not be empty.")
    lexical = lexical_candidates(
        conn, owner_id=owner_id, document_id=document_id, query=query, limit=lexical_limit
    )
    vector = vector_candidates(
        conn,
        owner_id=owner_id,
        document_id=document_id,
        embedding=encoder.embed_query(query),
        limit=vector_limit,
    )
    fused = reciprocal_rank_fusion(
        [[chunk_id for chunk_id, _ in lexical], [chunk_id for chunk_id, _ in vector]],
        k=rrf_k,
        top_n=top_n,
    )
    evidence = fetch_chunks(
        conn, owner_id=owner_id, document_id=document_id,
        chunk_ids=[item.chunk_id for item in fused],
    )
    hits: list[RetrievalHit] = []
    for item in fused:
        row = evidence.get(item.chunk_id)
        if row is None:
            continue
        hits.append(
            RetrievalHit(
                chunk_id=row.chunk_id,
                document_id=row.document_id,
                ordinal=row.ordinal,
                page_number=row.page_number,
                paragraph_number=row.paragraph_number,
                content=row.content,
                score=item.score,
                lexical_rank=item.ranks[0],
                vector_rank=item.ranks[1],
            )
        )
    return hits
