"""Acceptance gate 1: text PDFs yield exact text with physical page numbers."""

from io import BytesIO

import pytest
from pypdf import PdfWriter

from app.ingestion.fixtures import build_text_pdf
from app.ingestion.models import IngestionError
from app.ingestion.pdf import extract_pdf

PAGES = ["Alpha page one.", None, "Gamma page three.\nSecond line."]


def test_text_pdf_keeps_exact_text_and_physical_pages_across_blanks():
    result = extract_pdf(build_text_pdf(PAGES))
    assert result.kind == "pdf"
    assert [(chunk.ordinal, chunk.page_number) for chunk in result.chunks] == [(0, 1), (1, 3)]
    assert result.chunks[0].content == "Alpha page one."
    assert result.chunks[1].content == "Gamma page three.\nSecond line."
    assert all(chunk.paragraph_number is None for chunk in result.chunks)


@pytest.mark.parametrize(
    "data",
    [b"", b"This is not a PDF at all.", b"%PDF-1.4\ntrailing junk without objects"],
)
def test_invalid_and_empty_pdfs_fail_clearly(data):
    with pytest.raises(IngestionError) as error:
        extract_pdf(data)
    assert error.value.code == "pdf_malformed"


def test_encrypted_pdf_fails_before_text_checks():
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.encrypt("secret")
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(IngestionError) as error:
        extract_pdf(buffer.getvalue())
    assert error.value.code == "pdf_encrypted"


@pytest.mark.parametrize("pages", [[None, None], []])
def test_textless_pdfs_fail_with_paste_guidance(pages):
    with pytest.raises(IngestionError) as error:
        extract_pdf(build_text_pdf(pages))
    assert error.value.code == "pdf_textless"
    assert "Paste the text or use a text-based PDF" in str(error.value)


def test_over_limit_pdfs_fail_clearly():
    data = build_text_pdf(PAGES)
    with pytest.raises(IngestionError) as error:
        extract_pdf(data, max_bytes=10)
    assert error.value.code == "pdf_too_large"
    with pytest.raises(IngestionError) as error:
        extract_pdf(data, max_pages=1)
    assert error.value.code == "pdf_too_many_pages"
    with pytest.raises(IngestionError) as error:
        extract_pdf(data, max_text_chars=5)
    assert error.value.code == "pdf_too_large"


def test_long_page_splits_retain_page_number():
    result = extract_pdf(build_text_pdf(["alpha beta gamma delta"]), max_chunk_chars=10)
    assert [chunk.page_number for chunk in result.chunks] == [1] * len(result.chunks)
    assert [chunk.ordinal for chunk in result.chunks] == list(range(len(result.chunks)))
    assert len(result.chunks) > 1


def test_pdf_extraction_is_repeatable_and_typed():
    data = build_text_pdf(PAGES)
    assert extract_pdf(data) == extract_pdf(data)
    with pytest.raises(TypeError):
        extract_pdf("not bytes")  # type: ignore[arg-type]
