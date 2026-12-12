"""Offline OCR bounds, fixtures, validation, and review rules."""

from io import BytesIO

import pytest
from PIL import Image, ImageDraw
from pydantic import TypeAdapter
from pypdf import PdfReader, PdfWriter

from app.contracts import DocumentInput, PhotoDocument
from app.ingestion.fixtures import build_text_pdf
from app.ocr import (
    IMAGE_HARD_CAP,
    MAX_DRAFT_CHARS,
    MAX_OCR_PAGES,
    MIN_TEXT_CHARS,
    PHOTO_LIMIT,
    OcrError,
    PageImage,
    confirmed_chunks,
    is_blank_render,
    merge_page_chunks,
    photo_to_pdf,
    plan_pdf_pages,
    render_page,
    transcribe_and_validate,
    validate_confirmation,
    validate_photo,
    validate_transcription,
)

SECRET = "nonpublic fixture content"


def draw_text_image(text="Scanned hello world", size=(800, 600)):
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((50, 50), text, fill="black")
    return image


def image_only_pdf(text="Scanned hello world"):
    buffer = BytesIO()
    draw_text_image(text).save(buffer, format="PDF")
    return buffer.getvalue()


def test_photo_validation_accepts_png_and_jpeg():
    for format_name in ("PNG", "JPEG"):
        buffer = BytesIO()
        draw_text_image().save(buffer, format=format_name)
        assert validate_photo(buffer.getvalue()) == buffer.getvalue()


def test_photo_validation_rejects_bad_inputs():
    with pytest.raises(OcrError) as error:
        validate_photo(b"")
    assert error.value.code == "scan_unsupported"
    with pytest.raises(OcrError) as error:
        validate_photo(b"%PDF-1.4 fake")
    assert error.value.code == "scan_unsupported"
    with pytest.raises(OcrError) as error:
        validate_photo(b"\x89PNG\r\n\x1a\n" + b"\x00" * (PHOTO_LIMIT + 1))
    assert error.value.code == "scan_too_large"
    assert SECRET not in str(error.value)
    buffer = BytesIO()
    Image.new("RGB", (8100, 10), "white").save(buffer, format="PNG")
    with pytest.raises(OcrError) as error:
        validate_photo(buffer.getvalue())
    assert error.value.code == "scan_too_large"
    with pytest.raises(OcrError) as error:
        validate_photo(b"\x89PNG\r\n\x1a\nnot an image")
    assert error.value.code == "scan_unsupported"


def test_photo_to_pdf_embeds_one_page():
    buffer = BytesIO()
    draw_text_image("Handwritten notes here").save(buffer, format="JPEG", quality=92)
    raw = buffer.getvalue()
    pdf = photo_to_pdf(raw)
    assert pdf.startswith(b"%PDF-")
    reader = PdfReader(BytesIO(pdf))
    assert len(reader.pages) == 1
    assert raw in pdf  # JPEG bytes pass through untouched within bounds.
    image = render_page(pdf, 1)
    assert image.page_number == 1
    assert not is_blank_render(image)


def test_photo_contract_decodes_and_limits():
    import base64

    buffer = BytesIO()
    draw_text_image().save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    document = PhotoDocument.model_validate(
        {"title": "Scan", "kind": "photo", "content_base64": encoded}
    )
    assert document.photo_bytes() == buffer.getvalue()
    parsed = TypeAdapter(DocumentInput).validate_python(
        {"title": "Scan", "kind": "photo", "content_base64": encoded}
    )
    assert isinstance(parsed, PhotoDocument)


def test_plan_keeps_text_pages_and_flags_scans():
    text = "Readable text layer. " * 10
    pdf = build_text_pdf([None, text, None])
    plans = plan_pdf_pages(pdf)
    assert [(plan.page_number, plan.kind) for plan in plans] == [(1, "scan"), (2, "text"), (3, "scan")]
    assert plans[1].text is not None and len(plans[1].text) >= MIN_TEXT_CHARS
    mixed = PdfWriter()
    for reader in (PdfReader(BytesIO(build_text_pdf([text]))), PdfReader(BytesIO(image_only_pdf()))):
        mixed.add_page(reader.pages[0])
    buffer = BytesIO()
    mixed.write(buffer)
    plans = plan_pdf_pages(buffer.getvalue())
    assert [(plan.page_number, plan.kind) for plan in plans] == [(1, "text"), (2, "scan")]


def test_plan_rejects_tiny_text_layer_in_favor_of_render():
    plans = plan_pdf_pages(build_text_pdf(["Page 7"]))
    assert [(plan.page_number, plan.kind) for plan in plans] == [(1, "scan")]


def test_render_and_blank_detection():
    text = "Readable text layer. " * 10
    pdf = build_text_pdf([None, text])
    blank = render_page(pdf, 1)
    assert blank.page_number == 1
    assert is_blank_render(blank)
    filled = render_page(pdf, 2)
    assert not is_blank_render(filled)
    scan = render_page(image_only_pdf(), 1)
    assert not is_blank_render(scan)
    assert len(scan.data) <= IMAGE_HARD_CAP
    with pytest.raises(OcrError) as error:
        render_page(pdf, 9)
    assert error.value.code == "scan_unsupported"
    with pytest.raises(OcrError):
        render_page(b"not a pdf", 1)


def test_transcription_validation_and_span_merge():
    good = {
        "page_number": 2,
        "text": "Hello brave world",
        "uncertain_spans": [{"start": 6, "end": 11}, {"start": 0, "end": 7}],
        "has_readable_text": True,
    }
    proposal = validate_transcription(good, page_number=2)
    assert proposal.page_number == 2
    assert [(span.start, span.end) for span in proposal.uncertain_spans] == [(0, 11)]
    blank = validate_transcription(
        {"page_number": 1, "text": "", "uncertain_spans": [], "has_readable_text": False},
        page_number=1,
    )
    assert blank.text == "" and not blank.has_readable_text
    bad_cases = [
        {"page_number": 3, "text": "x", "uncertain_spans": [], "has_readable_text": True},
        {"page_number": 2, "text": "Hello", "uncertain_spans": [{"start": 0, "end": 99}],
         "has_readable_text": True},
        {"page_number": 2, "text": "Hello", "uncertain_spans": [{"start": 4, "end": 4}],
         "has_readable_text": True},
        {"page_number": 2, "text": "", "uncertain_spans": [], "has_readable_text": True},
        {"page_number": 2, "text": "x" * (MAX_DRAFT_CHARS + 1), "uncertain_spans": [],
         "has_readable_text": True},
        {"page_number": 2},
    ]
    for bad in bad_cases:
        with pytest.raises(OcrError) as error:
            validate_transcription(bad, page_number=2)
        assert error.value.code == "scan_ocr_failed"


def test_transcribe_and_validate_maps_failures():
    class ExplodingClient:
        def transcribe_page(self, *, page_number, image):
            raise ConnectionError("down")

    image = PageImage(page_number=1, data=b"img", media_type="image/png", width=8, height=8)
    with pytest.raises(OcrError) as error:
        transcribe_and_validate(ExplodingClient(), image)
    assert error.value.code == "scan_unavailable"

    class BadJsonClient:
        def transcribe_page(self, *, page_number, image):
            return "not json"

    with pytest.raises(OcrError) as error:
        transcribe_and_validate(BadJsonClient(), image)
    assert error.value.code == "scan_ocr_failed"


def test_confirmed_chunks_keep_page_numbers_and_dense_ordinals():
    chunks = confirmed_chunks([(3, "Third page text here."), (1, "First page text here.")])
    assert [(chunk.ordinal, chunk.page_number) for chunk in chunks] == [(0, 1), (1, 3)]
    assert confirmed_chunks([(2, "   \n  ")]) == []
    with pytest.raises(ValueError):
        confirmed_chunks([(0, "text")])


def test_merge_page_chunks_orders_by_page_and_rejects_empty():
    text_units = [(1, ["Text page one content here."])]
    confirmed = confirmed_chunks([(3, "Confirmed page three content.")])
    result = merge_page_chunks(text_units, confirmed)
    assert result.kind == "pdf"
    assert [(chunk.ordinal, chunk.page_number) for chunk in result.chunks] == [(0, 1), (1, 3)]
    with pytest.raises(OcrError) as error:
        merge_page_chunks([], [])
    assert error.value.code == "review_empty"


def test_review_decision_validation():
    assert validate_confirmation("  Hello\r\nworld  ", decision="confirm") == "Hello\nworld"
    assert validate_confirmation(None, decision="skip") is None
    assert validate_confirmation("ignored", decision="skip") is None
    with pytest.raises(OcrError) as error:
        validate_confirmation("   ", decision="confirm")
    assert error.value.code == "review_invalid"
    with pytest.raises(OcrError) as error:
        validate_confirmation("x" * (MAX_DRAFT_CHARS + 1), decision="confirm")
    assert error.value.code == "review_invalid"
    with pytest.raises(OcrError) as error:
        validate_confirmation("text", decision="publish")
    assert error.value.code == "review_invalid"


def test_ocr_errors_never_echo_input():
    with pytest.raises(OcrError) as error:
        validate_photo(f"not an image: {SECRET}".encode())
    assert SECRET not in str(error.value)
    assert MAX_OCR_PAGES >= 1


def test_scan_image_bytes_stay_bounded():
    buffer = BytesIO()
    Image.new("RGB", (3000, 3000), "white").save(buffer, format="PNG")
    image = render_page(photo_to_pdf(buffer.getvalue()), 1)
    assert max(image.width, image.height) <= 2200
    assert len(image.data) <= IMAGE_HARD_CAP
