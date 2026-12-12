"""Offline chunking logic over a synthetic word tokenizer."""

from uuid import UUID

import pytest

from app.ingestion.models import IngestionChunk
from app.retrieval.chunking import build_windows, stable_chunk_id
from app.retrieval.errors import RetrievalError
from app.retrieval.testing import WhitespaceTokenizer

TOKENIZER = WhitespaceTokenizer()
DOC = UUID("33333333-3333-4333-8333-333333333333")


def words(count, prefix="word"):
    return " ".join(f"{prefix}{index}" for index in range(count))


def unit(ordinal, content, **locator):
    return IngestionChunk(ordinal=ordinal, content=content, **locator)


def test_short_unit_yields_one_window_with_verified_offsets():
    source = unit(0, "Photosynthesis converts light into chemical energy.", page_number=2)
    (window,) = build_windows([source], TOKENIZER)
    assert window.ordinal == 0
    assert window.token_count == 6
    assert window.page_number == 2
    assert window.paragraph_number is None
    assert source.content[window.char_start : window.char_end] == window.content
    assert window.content == source.content


def test_long_unit_windows_overlap_by_fifty_tokens():
    source = unit(0, words(1200), page_number=1)
    windows = build_windows([source], TOKENIZER)
    assert [(w.token_start, w.token_end, w.token_count) for w in windows] == [
        (0, 500, 500),
        (450, 950, 500),
        (900, 1200, 300),
    ]
    assert [w.ordinal for w in windows] == [0, 1, 2]
    for window in windows:
        assert source.content[window.char_start : window.char_end] == window.content
    first, second = windows[0], windows[1]
    assert first.token_end - second.token_start == 50


def test_final_tail_is_preserved_not_dropped():
    (first, second) = build_windows([unit(0, words(510), paragraph_number=4)], TOKENIZER)
    assert (first.token_count, second.token_count) == (500, 60)
    assert second.paragraph_number == 4


def test_units_never_join_and_keep_their_locators():
    sources = [
        unit(0, words(600, "alpha"), page_number=1),
        unit(1, words(600, "beta"), page_number=3),
    ]
    windows = build_windows(sources, TOKENIZER)
    assert len(windows) == 4
    assert [w.ordinal for w in windows] == [0, 1, 2, 3]
    for window in windows:
        source = sources[window.unit_ordinal]
        assert source.content[window.char_start : window.char_end] == window.content
        assert window.page_number == source.page_number
    assert "beta0" not in windows[1].content
    assert "alpha599" not in windows[2].content


def test_blank_pages_do_not_shift_later_citations():
    sources = [unit(0, "First page text.", page_number=1), unit(1, "Third page.", page_number=3)]
    windows = build_windows(sources, TOKENIZER)
    assert [(w.page_number, w.content) for w in windows] == [
        (1, "First page text."),
        (3, "Third page."),
    ]


def test_chunking_is_deterministic_with_stable_ids():
    sources = [unit(0, words(900), page_number=1)]
    first = build_windows(sources, TOKENIZER)
    assert build_windows(sources, TOKENIZER) == first
    assert stable_chunk_id(DOC, 0, first[0].content) == stable_chunk_id(DOC, 0, first[0].content)
    assert stable_chunk_id(DOC, 0, first[0].content) != stable_chunk_id(
        DOC, 0, first[0].content + " changed"
    )
    assert stable_chunk_id(DOC, 0, first[0].content) != stable_chunk_id(DOC, 1, first[0].content)


def test_chunking_rejects_bad_input_loudly():
    with pytest.raises(ValueError):
        build_windows([], TOKENIZER)
    with pytest.raises(ValueError):
        build_windows([unit(0, "text", page_number=1)], TOKENIZER, window_tokens=0)
    with pytest.raises(ValueError):
        build_windows([unit(0, "text", page_number=1)], TOKENIZER, overlap=500)

    class EmptyTokenizer:
        def token_spans(self, text):
            return []

    with pytest.raises(RetrievalError) as error:
        build_windows([unit(0, "text", page_number=1)], EmptyTokenizer())
    assert error.value.code == "chunk_empty"
