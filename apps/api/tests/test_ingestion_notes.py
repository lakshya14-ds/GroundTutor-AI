"""Acceptance gate 2: pasted notes yield stable paragraph citations."""

import pytest

from app.ingestion.models import IngestionError
from app.ingestion.notes import extract_notes


def test_notes_split_blank_lines_crlf_wrapped_lines_and_mixed_scripts():
    text = (
        "Photosynthesis converts light into chemical energy.\r\n"
        "It happens in chloroplasts.\n"
        "\n"
        "   \n"
        "प्रकाश संश्लेषण में पौधे सूर्य के प्रकाश का उपयोग करते हैं।\r\n"
        "यह दो चरणों में होता है।\r\n"
        "\r\n"
        "Mixed scripts stay intact: light + प्रकाश."
    )
    result = extract_notes(text)
    assert result.kind == "text"
    assert [(chunk.ordinal, chunk.paragraph_number) for chunk in result.chunks] == [
        (0, 1),
        (1, 2),
        (2, 3),
    ]
    assert result.chunks[0].content == (
        "Photosynthesis converts light into chemical energy.\nIt happens in chloroplasts."
    )
    assert result.chunks[1].content == (
        "प्रकाश संश्लेषण में पौधे सूर्य के प्रकाश का उपयोग करते हैं।\n"
        "यह दो चरणों में होता है।"
    )
    assert result.chunks[2].content == "Mixed scripts stay intact: light + प्रकाश."
    assert all(chunk.page_number is None for chunk in result.chunks)


@pytest.mark.parametrize("text", ["", "   ", "\n \r\n\t\n", " \t "])
def test_whitespace_only_notes_fail_clearly(text):
    with pytest.raises(IngestionError) as error:
        extract_notes(text)
    assert error.value.code == "text_empty"
    assert "Paste study notes" in str(error.value)


def test_oversized_notes_fail_without_echoing_content():
    secret = "sensitive learner sentence"
    with pytest.raises(IngestionError) as error:
        extract_notes(secret * 10, max_chars=20)
    assert error.value.code == "text_too_large"
    assert secret not in str(error.value)


def test_long_paragraph_splits_prefer_line_joints_and_keep_locator():
    paragraph = "aa bb\ncc dd\nee ff\ngg hh"
    result = extract_notes(paragraph, max_chunk_chars=12)
    assert len(result.chunks) > 1
    assert [chunk.paragraph_number for chunk in result.chunks] == [1] * len(result.chunks)
    assert [chunk.ordinal for chunk in result.chunks] == list(range(len(result.chunks)))
    assert "\n".join(chunk.content for chunk in result.chunks) == paragraph


def test_long_paragraph_without_joints_falls_back_to_hard_cuts():
    paragraph = "abcdefghijklmnopqrstuvwxyz"
    result = extract_notes(paragraph, max_chunk_chars=10)
    assert [chunk.content for chunk in result.chunks] == ["abcdefghij", "klmnopqrst", "uvwxyz"]
    assert [chunk.paragraph_number for chunk in result.chunks] == [1, 1, 1]


def test_notes_are_repeatable_and_typed():
    result = extract_notes("First paragraph.\n\nSecond paragraph.")
    assert extract_notes("First paragraph.\n\nSecond paragraph.") == result
    with pytest.raises(TypeError):
        extract_notes(None)  # type: ignore[arg-type]
