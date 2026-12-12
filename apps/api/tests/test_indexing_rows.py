"""Offline indexing row shaping (pure; database writes use scripts)."""

from uuid import UUID

import pytest

from app.indexing import build_chunk_rows, stable_topic_id
from app.ingestion.models import IngestionChunk
from app.retrieval.chunking import build_windows, stable_chunk_id
from app.retrieval.errors import RetrievalError
from app.retrieval.testing import WhitespaceTokenizer

DOC = UUID("44444444-4444-4444-8444-444444444444")
OWNER = UUID("55555555-5555-4555-8555-555555555555")


def windows_and_embeddings():
    units = [IngestionChunk(ordinal=0, content="alpha beta gamma delta", page_number=1)]
    windows = build_windows(units, WhitespaceTokenizer())
    return windows, [[0.05] * 384]


def test_chunk_rows_carry_deterministic_ids_and_vector_literals():
    windows, embeddings = windows_and_embeddings()
    (row,) = build_chunk_rows(windows, embeddings, document_id=DOC, owner_id=OWNER)
    assert row["id"] == str(stable_chunk_id(DOC, 0, "alpha beta gamma delta"))
    assert row["document_id"] == str(DOC)
    assert row["owner_id"] == str(OWNER)
    assert (row["ordinal"], row["page_number"], row["paragraph_number"]) == (0, 1, None)
    assert row["content"] == "alpha beta gamma delta"
    assert row["embedding"].startswith("[0.05,")
    assert row["embedding"].count(",") == 383


def test_chunk_rows_reject_untrusted_identity_and_bad_vectors():
    windows, embeddings = windows_and_embeddings()
    with pytest.raises(TypeError):
        build_chunk_rows(windows, embeddings, document_id="x", owner_id=OWNER)
    with pytest.raises(ValueError):
        build_chunk_rows(windows, [], document_id=DOC, owner_id=OWNER)
    with pytest.raises(ValueError):
        build_chunk_rows([], [], document_id=DOC, owner_id=OWNER)
    with pytest.raises(RetrievalError) as error:
        build_chunk_rows(windows, [[0.1] * 100], document_id=DOC, owner_id=OWNER)
    assert error.value.code == "embedding_invalid"
    with pytest.raises(RetrievalError) as error:
        build_chunk_rows(windows, [[float("nan")] * 384], document_id=DOC, owner_id=OWNER)
    assert error.value.code == "embedding_invalid"


def test_topic_ids_are_deterministic_per_document_title():
    assert stable_topic_id(DOC, "Photosynthesis") == stable_topic_id(DOC, "photosynthesis ")
    assert stable_topic_id(DOC, "A") != stable_topic_id(DOC, "B")
    with pytest.raises(TypeError):
        stable_topic_id("x", "A")
