"""Offline TestEncoder behavior: deterministic hashed lexical vectors."""

import math

import pytest

from app.retrieval.embeddings import MAX_QUERY_TOKENS, TestEncoder
from app.retrieval.errors import RetrievalError


def norm(vector):
    return math.sqrt(sum(value * value for value in vector))


def cosine(left, right):
    return sum(a * b for a, b in zip(left, right, strict=True))


def test_vectors_are_384_finite_and_normalized():
    vectors = TestEncoder().embed_passages(["Photosynthesis converts light.", "Second passage here."])
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == 384
        assert all(math.isfinite(value) for value in vector)
        assert norm(vector) == pytest.approx(1.0)


def test_encoder_is_deterministic_and_order_preserving():
    texts = ["alpha beta", "gamma delta epsilon"]
    assert TestEncoder().embed_passages(texts) == TestEncoder().embed_passages(texts)
    assert TestEncoder().embed_query("alpha beta") != TestEncoder().embed_query("gamma delta")


def test_similar_text_scores_above_unrelated_text():
    encoder = TestEncoder()
    query = encoder.embed_query("photosynthesis converts light energy")
    close = encoder.embed_query("photosynthesis converts light energy in plants")
    far = encoder.embed_query("quantum banana zebra xylophone quarry")
    assert cosine(query, close) > cosine(query, far)


def test_empty_and_overlong_inputs_fail_clearly():
    encoder = TestEncoder()
    with pytest.raises(RetrievalError) as error:
        encoder.embed_passages(["   "])
    assert error.value.code == "chunk_empty"
    with pytest.raises(RetrievalError) as error:
        encoder.embed_query("  ")
    assert error.value.code == "query_empty"
    with pytest.raises(RetrievalError) as error:
        encoder.embed_query("word " * (MAX_QUERY_TOKENS + 1))
    assert error.value.code == "query_too_long"
