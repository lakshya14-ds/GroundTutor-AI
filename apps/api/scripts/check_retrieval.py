"""Gate 2: real-model retrieval quality on a distractor corpus (DB + ONNX).

Indexes one synthetic text document (14 windows: 1 known evidence paragraph,
2 near-miss distractors, 11 far distractors) through the trusted seam, then
retrieves with an English query and a Hindi query. Both must surface the same
known English evidence in the fused top eight; expected and actual ranks are
printed. Cleans up all rows and the disposable user.

Needs provisioned weights, DATABASE_URL, and Supabase API settings in the
ignored .env. Run from the repo root::

    uv run --directory apps/api python -m scripts.check_retrieval
"""

from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
from dotenv import dotenv_values

from app.indexing import index_document_chunks, set_document_status
from app.ingestion.notes import extract_notes
from app.retrieval.chunking import build_windows
from app.retrieval.embeddings import E5OnnxEncoder
from app.retrieval.search import hybrid_search
from app.retrieval.tokenizer import E5WindowTokenizer

TARGET = (
    "In photosynthesis, light-dependent reactions run in the thylakoid "
    "membranes of the chloroplast, splitting water to release oxygen."
)
NEAR_MISS = [
    "The Calvin cycle fixes carbon dioxide into sugar in the chloroplast stroma.",
    "Chlorophyll pigments absorb red and blue light and reflect green light.",
]
FAR = [
    "माइटोकॉन्ड्रिया कोशिकीय श्वसन द्वारा एटीपी बनाता है।",
    "Mitochondria produce ATP through cellular respiration in the cytoplasm.",
    "The water cycle moves moisture by evaporation, condensation, and rain.",
    "Quadratic equations factor into two linear terms over the reals.",
    "The Roman republic built roads, aqueducts, and a standing army.",
    "Ocean tides follow the gravitational pull of the moon and sun.",
    "Steel alloys gain hardness from controlled carbon content.",
    "Bird migration follows seasonal food supplies across continents.",
    "The printing press spread literacy through cheap books.",
    "Volcanoes erupt when magma pressure exceeds the crust strength.",
    "Chess openings control the center and develop minor pieces.",
    "Bread dough rises as yeast ferments sugars into gas.",
]
ENGLISH_QUERY = "Where do the light-dependent reactions of photosynthesis occur?"
KEYWORD_QUERY = "light-dependent reactions thylakoid"
HINDI_QUERY = "प्रकाश संश्लेषण में प्रकाश अभिक्रियाएँ कहाँ होती हैं?"
HINDI_LEXICAL_QUERY = "माइटोकॉन्ड्रिया एटीपी"


def rank_of(hits, ordinal):
    for position, hit in enumerate(hits, 1):
        if hit.ordinal == ordinal:
            return position
    return None


def main() -> None:
    repo = Path(__file__).resolve().parents[3]
    env = dotenv_values(repo / ".env", encoding="utf-8-sig")
    assert env.get("DATABASE_URL") and env.get("SUPABASE_URL"), "test .env is required"
    corpus = "\n\n".join([TARGET, *NEAR_MISS, *FAR])
    units = list(extract_notes(corpus).chunks)
    assert len(units) == 15, f"expected 15 paragraphs, got {len(units)}"
    windows = build_windows(units, E5WindowTokenizer())
    assert len(windows) == 15, "each short paragraph must stay one window"
    encoder = E5OnnxEncoder()
    embeddings = encoder.embed_passages([window.content for window in windows])

    user_id = doc_id = None
    with psycopg.connect(env["DATABASE_URL"], sslmode="require", connect_timeout=15) as db:
        try:
            signup = httpx.post(
                env["SUPABASE_URL"] + "/auth/v1/signup",
                headers={"apikey": env["SUPABASE_PUBLISHABLE_KEY"]},
                json={},
                timeout=20,
            )
            signup.raise_for_status()
            user_id = UUID(signup.json()["user"]["id"])
            doc_id = uuid4()
            with db.transaction():
                db.execute(
                    "insert into public.documents (id, owner_id, title, kind, source_text)"
                    " values (%s, %s, 'Retrieval fixture', 'text', %s)",
                    (doc_id, user_id, corpus),
                )
            set_document_status(
                db, document_id=doc_id, owner_id=user_id,
                status="processing", expected_from="pending",
            )
            stored = index_document_chunks(
                db, document_id=doc_id, owner_id=user_id,
                windows=windows, embeddings=embeddings,
            )
            assert len(stored) == 15
            set_document_status(
                db, document_id=doc_id, owner_id=user_id,
                status="ready", expected_from="processing",
            )
            english = hybrid_search(
                db, encoder, owner_id=user_id, document_id=doc_id, query=ENGLISH_QUERY
            )
            keyword = hybrid_search(
                db, encoder, owner_id=user_id, document_id=doc_id, query=KEYWORD_QUERY
            )
            hindi = hybrid_search(
                db, encoder, owner_id=user_id, document_id=doc_id, query=HINDI_QUERY
            )
            hindi_lexical = hybrid_search(
                db, encoder, owner_id=user_id, document_id=doc_id, query=HINDI_LEXICAL_QUERY
            )
            english_rank = rank_of(english, 0)
            keyword_rank = rank_of(keyword, 0)
            hindi_rank = rank_of(hindi, 0)
            hindi_hit = next(hit for hit in hindi_lexical if hit.ordinal == 3)
            print("corpus windows: 15 (top-8 is nontrivial); target ordinal: 0")
            print(f"EN natural fused rank: {english_rank} (expected <= 8)")
            print(f"EN keyword fused rank: {keyword_rank} (expected 1)")
            print(f"HI fused rank: {hindi_rank} (expected <= 8)")
            print(f"HI lexical-only check: ordinal 3 at fused rank {rank_of(hindi_lexical, 3)}")
            print("EN top-3 ordinals:", [hit.ordinal for hit in english[:3]])
            print("HI top-3 ordinals:", [hit.ordinal for hit in hindi[:3]])
            assert english_rank is not None and english_rank <= 8, "EN missed the evidence"
            assert keyword_rank == 1, "keyword query did not top-rank the evidence"
            keyword_hit = next(hit for hit in keyword if hit.ordinal == 0)
            assert keyword_hit.lexical_rank == 1, "lexical channel missed EN evidence"
            assert hindi_rank is not None and hindi_rank <= 8, "HI missed the evidence"
            assert hindi_hit.lexical_rank == 1, "lexical channel missed Hindi tokens"
        finally:
            db.rollback()
            if user_id is not None:
                db.execute("delete from auth.users where id = %s and is_anonymous", (user_id,))
                db.commit()
                remaining = db.execute(
                    "select count(*) from public.chunks where owner_id = %s", (user_id,)
                ).fetchone()
                assert remaining == (0,), "fixture chunks survived cleanup"
    print("PASS: EN and HI queries both retrieved the known English evidence.")


if __name__ == "__main__":
    main()
