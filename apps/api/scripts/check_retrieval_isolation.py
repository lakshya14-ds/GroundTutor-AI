"""Gate 3: SQL isolation with two learners and shared content (real DB).

Two synthetic learners own three documents with byte-identical content, so
only owner/document scoping can separate them. Asserts lexical, vector, and
fused retrieval for the active document return owned rows only, evidence
lookups drop foreign IDs, cross-document topic evidence cannot persist, and
empty searches return nothing. Uses the deterministic test encoder plus real
PostgreSQL queries; no model weights needed. Cleans up everything.

Needs DATABASE_URL and Supabase API settings in the ignored .env. Run::

    uv run --directory apps/api python -m scripts.check_retrieval_isolation
"""

from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
from dotenv import dotenv_values

from app.indexing import index_document_chunks, set_document_status, store_topics
from app.ingestion.notes import extract_notes
from app.retrieval.chunking import build_windows
from app.retrieval.embeddings import TestEncoder
from app.retrieval.errors import RetrievalError
from app.retrieval.search import (
    fetch_chunks,
    hybrid_search,
    lexical_candidates,
    vector_candidates,
)
from app.retrieval.testing import WhitespaceTokenizer
from app.topics import GroundedTopic

SHARED = "Chloroplasts convert sunlight into chemical energy for the plant."
QUERY = "sunlight chemical energy plant"


def signup(project: httpx.Client) -> UUID:
    response = project.post("/auth/v1/signup", json={})
    response.raise_for_status()
    return UUID(response.json()["user"]["id"])


def make_document(db, owner: UUID, title: str) -> UUID:
    doc = uuid4()
    with db.transaction():
        db.execute(
            "insert into public.documents (id, owner_id, title, kind, source_text)"
            " values (%s, %s, %s, 'text', %s)",
            (doc, owner, title, SHARED),
        )
    return doc


def index(db, owner: UUID, doc: UUID, encoder: TestEncoder) -> UUID:
    set_document_status(
        db, document_id=doc, owner_id=owner, status="processing", expected_from="pending"
    )
    windows = build_windows(list(extract_notes(SHARED).chunks), WhitespaceTokenizer())
    (chunk_id,) = index_document_chunks(
        db, document_id=doc, owner_id=owner, windows=windows,
        embeddings=encoder.embed_passages([windows[0].content]),
    )
    set_document_status(
        db, document_id=doc, owner_id=owner, status="ready", expected_from="processing"
    )
    return chunk_id


def main() -> None:
    repo = Path(__file__).resolve().parents[3]
    env = dotenv_values(repo / ".env", encoding="utf-8-sig")
    assert env.get("DATABASE_URL") and env.get("SUPABASE_URL"), "test .env is required"
    encoder = TestEncoder()
    users: list[UUID] = []
    with (
        psycopg.connect(env["DATABASE_URL"], sslmode="require", connect_timeout=15) as db,
        httpx.Client(
            base_url=env["SUPABASE_URL"],
            headers={"apikey": env["SUPABASE_PUBLISHABLE_KEY"]},
            timeout=20,
        ) as project,
    ):
        try:
            owner_a, owner_b = signup(project), signup(project)
            users = [owner_a, owner_b]
            doc_a1 = make_document(db, owner_a, "Owner A active")
            doc_a2 = make_document(db, owner_a, "Owner A inactive")
            doc_b1 = make_document(db, owner_b, "Owner B")
            chunk_a1 = index(db, owner_a, doc_a1, encoder)
            chunk_a2 = index(db, owner_a, doc_a2, encoder)
            chunk_b1 = index(db, owner_b, doc_b1, encoder)

            lexical = lexical_candidates(
                db, owner_id=owner_a, document_id=doc_a1, query=QUERY
            )
            assert [row[0] for row in lexical] == [chunk_a1], "lexical leaked"
            vector = vector_candidates(
                db, owner_id=owner_a, document_id=doc_a1,
                embedding=encoder.embed_query(QUERY),
            )
            assert [row[0] for row in vector] == [chunk_a1], "vector leaked"
            hits = hybrid_search(
                db, encoder, owner_id=owner_a, document_id=doc_a1, query=QUERY
            )
            assert [hit.chunk_id for hit in hits] == [chunk_a1], "fused leaked"
            assert hits[0].content == SHARED
            peer_hits = hybrid_search(
                db, encoder, owner_id=owner_b, document_id=doc_b1, query=QUERY
            )
            assert [hit.chunk_id for hit in peer_hits] == [chunk_b1], "peer scope wrong"
            assert fetch_chunks(
                db, owner_id=owner_a, document_id=doc_a1, chunk_ids=[chunk_a2, chunk_b1]
            ) == {}, "evidence lookup leaked"
            nonsense = hybrid_search(
                db, encoder, owner_id=owner_a, document_id=doc_a1, query="zzzqqq nnnmmm"
            )
            assert [hit.chunk_id for hit in nonsense] == [chunk_a1]
            assert nonsense[0].lexical_rank is None, "lexical should miss"
            assert nonsense[0].vector_rank == 1, "vector-only fusion wrong"

            foreign = GroundedTopic(title="Leak", evidence=((chunk_b1, SHARED),))
            try:
                store_topics(db, document_id=doc_a1, owner_id=owner_a, topics=[foreign])
            except RetrievalError as error:
                assert error.code == "indexing_aborted", error.code
            else:
                raise AssertionError("cross-document evidence persisted")
            own = GroundedTopic(title="Owned", evidence=((chunk_a1, SHARED), (chunk_a1, SHARED[:32])))
            (topic_id,) = store_topics(
                db, document_id=doc_a1, owner_id=owner_a, topics=[own]
            )
            evidence = db.execute(
                "select topic_id, chunk_id from public.topic_evidence"
                " where owner_id = %s and document_id = %s",
                (owner_a, doc_a1),
            ).fetchall()
            assert evidence == [(topic_id, chunk_a1)], "multiple quotes must share one stored chunk mapping"
        finally:
            db.rollback()
            if users:
                db.execute(
                    "delete from auth.users where id = any(%s) and is_anonymous",
                    ([str(user) for user in users],),
                )
                db.commit()
                counts = {
                    "chunks": "select count(*) from public.chunks where owner_id = any(%s)",
                    "topics": "select count(*) from public.topics where owner_id = any(%s)",
                    "topic_evidence": (
                        "select count(*) from public.topic_evidence where owner_id = any(%s)"
                    ),
                    "documents": (
                        "select count(*) from public.documents where owner_id = any(%s)"
                    ),
                }
                for table, statement in counts.items():
                    remaining = db.execute(
                        statement, ([str(user) for user in users],)
                    ).fetchone()
                    assert remaining == (0,), f"{table} survived cleanup"
    print("PASS: lexical/vector/fused SQL isolated two learners and three documents.")


if __name__ == "__main__":
    main()
