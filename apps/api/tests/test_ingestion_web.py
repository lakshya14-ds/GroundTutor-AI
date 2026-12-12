"""Acceptance gate 3: article fixtures yield stable paragraph citations."""

import pytest

from app.ingestion.fixtures import HTML_ARTICLE
from app.ingestion.models import PASTE_FALLBACK, IngestionError
from app.ingestion.web import extract_article

EXPECTED_PARAGRAPHS = [
    "Photosynthesis Basics",
    "Photosynthesis converts light into chemical energy.",
    "It happens in two stages: light-dependent reactions and the Calvin cycle.",
    "Key Inputs",
    "- Sunlight",
    "- Water",
    "- Carbon dioxide",
    "Plants release oxygen as a byproduct.",
]


def test_article_keeps_main_text_with_stable_paragraph_locators():
    result = extract_article(
        HTML_ARTICLE.encode("utf-8"),
        source_url="https://example.org/article",
        fetched_url="https://example.org/article",
    )
    assert result.kind == "url"
    assert [chunk.content for chunk in result.chunks] == EXPECTED_PARAGRAPHS
    assert [(chunk.ordinal, chunk.paragraph_number) for chunk in result.chunks] == [
        (index, index + 1) for index in range(len(EXPECTED_PARAGRAPHS))
    ]
    assert result.source_url == "https://example.org/article"
    assert result.fetched_url == "https://example.org/article"


def test_headings_and_list_items_never_merge_into_one_citation():
    result = extract_article(HTML_ARTICLE)
    contents = [chunk.content for chunk in result.chunks]
    assert "Photosynthesis Basics" in contents
    assert "Key Inputs" in contents
    assert contents.count("- Sunlight") == 1
    assert contents.count("- Water") == 1
    assert contents.count("- Carbon dioxide") == 1
    joined = "\n".join(contents)
    for dropped in ("Home", "Archive", "Privacy", "Reader comment"):
        assert dropped not in joined


@pytest.mark.parametrize(
    "html",
    [
        b"",
        "<html><head><title>Empty</title></head><body></body></html>",
        "<html><body><script>var x = 1;</script></body></html>",
    ],
)
def test_empty_extraction_returns_paste_fallback(html):
    with pytest.raises(IngestionError) as error:
        extract_article(html)
    assert error.value.code == "url_unreadable"
    assert PASTE_FALLBACK in str(error.value)


def test_oversized_html_returns_paste_fallback():
    with pytest.raises(IngestionError) as error:
        extract_article(b"<p>" + b"x" * 100 + b"</p>", max_html_bytes=10)
    assert error.value.code == "url_too_large"
    assert PASTE_FALLBACK in str(error.value)


def test_article_extraction_is_repeatable_across_bytes_and_str():
    from_bytes = extract_article(HTML_ARTICLE.encode("utf-8"))
    assert extract_article(HTML_ARTICLE.encode("utf-8")) == from_bytes
    assert extract_article(HTML_ARTICLE) == from_bytes
    with pytest.raises(TypeError):
        extract_article(42)  # type: ignore[arg-type]
