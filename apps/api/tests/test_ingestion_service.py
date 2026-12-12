"""Acceptance gate 5: repeatability, ownership binding, and service wiring."""

import asyncio
from uuid import UUID, uuid4

import pytest

from app.ingestion import service
from app.ingestion.fetch import FetchedPage
from app.ingestion.fixtures import HTML_ARTICLE, SAMPLE_NOTES, build_text_pdf
from app.ingestion.service import (
    ingest_fetched_page,
    ingest_notes_text,
    ingest_pdf_bytes,
    ingest_url,
    to_chunk_rows,
)

DOCUMENT_ID = UUID("11111111-1111-4111-8111-111111111111")
OWNER_ID = UUID("22222222-2222-4222-8222-222222222222")
PDF_PAGES = ["Service page one.", None, "Service page three."]


def test_service_paths_shape_exact_chunk_rows_for_persistence():
    pdf_rows = to_chunk_rows(
        ingest_pdf_bytes(build_text_pdf(PDF_PAGES)),
        document_id=DOCUMENT_ID,
        owner_id=OWNER_ID,
    )
    assert pdf_rows == [
        {
            "document_id": str(DOCUMENT_ID),
            "owner_id": str(OWNER_ID),
            "ordinal": 0,
            "page_number": 1,
            "paragraph_number": None,
            "content": "Service page one.",
        },
        {
            "document_id": str(DOCUMENT_ID),
            "owner_id": str(OWNER_ID),
            "ordinal": 1,
            "page_number": 3,
            "paragraph_number": None,
            "content": "Service page three.",
        },
    ]

    notes_rows = to_chunk_rows(
        ingest_notes_text(SAMPLE_NOTES), document_id=DOCUMENT_ID, owner_id=OWNER_ID
    )
    assert [row["paragraph_number"] for row in notes_rows] == [1, 2, 3]
    assert [row["ordinal"] for row in notes_rows] == [0, 1, 2]
    assert all(row["page_number"] is None for row in notes_rows)

    page = FetchedPage(
        source_url="https://example.org/article",
        final_url="https://example.org/article",
        status=200,
        content_type="text/html",
        html=HTML_ARTICLE.encode("utf-8"),
    )
    web_result = ingest_fetched_page(page)
    assert web_result.source_url == "https://example.org/article"
    assert web_result.fetched_url == "https://example.org/article"
    web_rows = to_chunk_rows(
        web_result, document_id=DOCUMENT_ID, owner_id=OWNER_ID
    )
    assert len(web_rows) == 8
    assert web_rows[0]["content"] == "Photosynthesis Basics"
    for row in web_rows:
        assert set(row) == {
            "document_id",
            "owner_id",
            "ordinal",
            "page_number",
            "paragraph_number",
            "content",
        }
        assert row["page_number"] is None
        assert row["paragraph_number"] is not None


def test_owners_and_paths_cannot_be_substituted():
    result = ingest_notes_text("One paragraph.")
    assert not hasattr(result, "owner_id")
    assert not hasattr(result, "document_id")
    other_owner, other_document = uuid4(), uuid4()
    rows = to_chunk_rows(result, document_id=other_document, owner_id=other_owner)
    assert rows[0]["owner_id"] == str(other_owner)
    assert rows[0]["document_id"] == str(other_document)
    with pytest.raises(TypeError):
        to_chunk_rows(result, document_id="not-a-uuid", owner_id=other_owner)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        to_chunk_rows(result, document_id=other_document, owner_id=str(other_owner))  # type: ignore[arg-type]


def test_repeated_ingestion_of_canonical_inputs_is_identical():
    pdf = build_text_pdf(PDF_PAGES)
    assert ingest_pdf_bytes(pdf) == ingest_pdf_bytes(pdf)
    assert ingest_notes_text(SAMPLE_NOTES) == ingest_notes_text(SAMPLE_NOTES)
    html = HTML_ARTICLE.encode("utf-8")
    first = ingest_fetched_page(
        FetchedPage(
            source_url="https://example.org/a",
            final_url="https://example.org/a",
            status=200,
            content_type="text/html",
            html=html,
        )
    )
    second = ingest_fetched_page(
        FetchedPage(
            source_url="https://example.org/a",
            final_url="https://example.org/a",
            status=200,
            content_type="text/html",
            html=html,
        )
    )
    assert first == second


def test_ingest_url_wires_fetch_to_extraction(monkeypatch):
    async def fake_fetch(url, *, limits=None):
        assert url == "https://example.org/article"
        return FetchedPage(
            source_url=url,
            final_url=url,
            status=200,
            content_type="text/html",
            html=HTML_ARTICLE.encode("utf-8"),
        )

    monkeypatch.setattr(service, "fetch_html", fake_fetch)
    result = asyncio.run(ingest_url("https://example.org/article"))
    assert result.kind == "url"
    assert next(chunk.content for chunk in result.chunks) == "Photosynthesis Basics"
