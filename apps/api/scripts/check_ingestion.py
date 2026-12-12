"""Exercise all three ingestion paths on offline fixtures and emit chunk rows.

Runs PDF, pasted-notes, and fetched-article extraction twice each, checks the
exact chunk records the next phase will consume, and prints them as JSON with
fixed synthetic identity. No network, credentials, or learner data involved.
"""

import json
from uuid import UUID

from app.ingestion.fetch import ExchangeResult, fetch_html_sync
from app.ingestion.fixtures import HTML_ARTICLE, SAMPLE_NOTES, build_text_pdf
from app.ingestion.service import (
    ingest_fetched_page,
    ingest_notes_text,
    ingest_pdf_bytes,
    to_chunk_rows,
)

DOCUMENT_ID = UUID("00000000-0000-4000-8000-000000000001")
OWNER_ID = UUID("00000000-0000-4000-8000-000000000002")
PDF_PAGES = ["Alpha page one.", None, "Gamma page three.\nSecond line."]
FETCH_IP = "93.184.216.34"


def check_pdf() -> list[dict]:
    data = build_text_pdf(PDF_PAGES)
    first, second = ingest_pdf_bytes(data), ingest_pdf_bytes(data)
    assert first == second, "PDF extraction is not repeatable"
    rows = to_chunk_rows(first, document_id=DOCUMENT_ID, owner_id=OWNER_ID)
    assert [(row["ordinal"], row["page_number"]) for row in rows] == [(0, 1), (1, 3)]
    assert rows[0]["content"] == "Alpha page one."
    assert rows[1]["content"] == "Gamma page three.\nSecond line."
    return rows


def check_notes() -> list[dict]:
    first, second = ingest_notes_text(SAMPLE_NOTES), ingest_notes_text(SAMPLE_NOTES)
    assert first == second, "notes extraction is not repeatable"
    rows = to_chunk_rows(first, document_id=DOCUMENT_ID, owner_id=OWNER_ID)
    assert [row["paragraph_number"] for row in rows] == [1, 2, 3]
    assert rows[0]["content"].startswith("Photosynthesis converts light")
    assert "प्रकाश" in rows[1]["content"]
    return rows


def check_url() -> list[dict]:
    html = HTML_ARTICLE.encode("utf-8")
    calls: list[dict] = []

    def transport(**kwargs):
        calls.append(kwargs)
        return ExchangeResult(
            status=200,
            headers=(("content-type", "text/html; charset=utf-8"),),
            body=html,
        )

    def resolve(host, port):
        assert (host, port) == ("example.org", 443)
        return [FETCH_IP]

    first = fetch_html_sync(
        "https://example.org/article", resolver=resolve, transport=transport
    )
    second = fetch_html_sync(
        "https://example.org/article", resolver=resolve, transport=transport
    )
    assert first == second, "fetch results differ between runs"
    assert [call["ip"] for call in calls] == [FETCH_IP, FETCH_IP]
    assert calls[0]["server_host"] == "example.org"
    result = ingest_fetched_page(first)
    assert ingest_fetched_page(second) == result, "article extraction is not repeatable"
    rows = to_chunk_rows(result, document_id=DOCUMENT_ID, owner_id=OWNER_ID)
    assert len(rows) == 8
    assert rows[0]["content"] == "Photosynthesis Basics"
    assert rows[6]["content"] == "- Carbon dioxide"
    return rows


def main() -> None:
    report = {"pdf": check_pdf(), "text": check_notes(), "url": check_url()}
    total = sum(len(rows) for rows in report.values())
    print(json.dumps(report, ensure_ascii=True, indent=2))
    print(f"PASS: pdf/notes/url fixtures yielded {total} stable chunk rows offline.")


if __name__ == "__main__":
    main()
