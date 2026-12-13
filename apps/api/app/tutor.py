"""Trusted workers called after the API verifies learner ownership."""

import asyncio
import os
from collections.abc import Callable
from datetime import datetime
from functools import cache
from threading import Lock
from uuid import UUID

import psycopg
from fastapi import HTTPException

from app import indexing
from app.contracts import (
    AskRequest,
    AskResult,
    Attempt,
    AttemptRequest,
    Document,
    Question,
    QuestionRequest,
    ReviewPage,
    Transcript,
)
from app.grading import GradingError, MetaSparkGradingClient
from app.ingestion.models import IngestionChunk, IngestionError, IngestionResult
from app.ingestion.normalize import MAX_CHUNK_CHARS, split_long_unit
from app.ingestion.pdf import MAX_PDF_TEXT_CHARS
from app.ingestion.service import ingest_notes_text, ingest_url
from app.ocr import (
    MAX_OCR_PAGES,
    MetaSparkOcrClient,
    OcrError,
    confirmed_chunks,
    is_blank_render,
    merge_page_chunks,
    plan_pdf_pages,
    render_page,
    transcribe_and_validate,
)
from app.qa import MetaSparkQAClient, QAError
from app.questions import MetaSparkQuestionClient, QuestionError
from app.retrieval.chunking import build_windows
from app.retrieval.e5_artifacts import (
    QUANTIZED_FILENAME,
    artifacts_dir,
    model_filename,
    verify_artifacts,
)
from app.retrieval.embeddings import E5OnnxEncoder, quantized_memory_lock
from app.retrieval.errors import RetrievalError
from app.retrieval.tokenizer import E5WindowTokenizer, trim_heap
from app.reviews import ReviewError
from app.smoke import DEFAULT_MODEL
from app.topics import MetaSparkClient, TopicContext, extract_topics
from app.voice import MetaVoiceClient, VoiceError, transcribe_audio

encoder_lock = Lock()


def error_response(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def run[T](operation: Callable[..., T], *args, **kwargs) -> T:
    dsn = os.getenv("DATABASE_URL")
    key = os.getenv("META_API_KEY")
    if not dsn or not key:
        raise error_response(503, "tutor_unavailable", "The tutor is temporarily unavailable.")
    try:
        with psycopg.connect(dsn, sslmode="require", connect_timeout=10, autocommit=True) as db:
            return operation(db, key, os.getenv("META_SPARK_MODEL") or DEFAULT_MODEL, *args, **kwargs)
    except (GradingError, QuestionError, QAError, RetrievalError, IngestionError, OcrError, VoiceError, ReviewError) as error:
        status = 422
        if error.code in {"indexing_aborted", "grading_stale", "review_conflict", "review_not_due", "review_stale"}:
            status = 409
        elif error.code.endswith("_unavailable"):
            status = 503
        raise error_response(status, error.code, error.public_message) from None
    except psycopg.Error:
        raise error_response(503, "tutor_unavailable", "The tutor is temporarily unavailable.") from None


@cache
def load_encoder() -> E5OnnxEncoder:
    return E5OnnxEncoder()


def get_encoder() -> E5OnnxEncoder:
    with encoder_lock:
        return load_encoder()


@cache
def window_tokenizer() -> E5WindowTokenizer:
    return E5WindowTokenizer(directory=get_encoder().directory)


def warm_encoder() -> None:
    """Verify E5 weights on startup and eagerly warm only full-precision weights.

    In 512 MB quantized deployments, skip holding both the 250 MB tokenizer and
    ONNX session warm at idle so incoming uploads retain full memory headroom.
    """
    try:
        root = artifacts_dir()
        filename = model_filename()
        if not (root / filename).is_file():
            return
        if filename == QUANTIZED_FILENAME:
            verify_artifacts(root)
            return
        encoder = get_encoder()
        _ = encoder.session, encoder.tokenizer
    except (OSError, RetrievalError):
        # Leave cold load error reporting to the active request path when preparation/Q&A runs.
        return


def _guard_idle(db: psycopg.Connection, document_id: UUID) -> None:
    """Fail review writes while preparation holds the document lock."""
    locked = db.execute(
        "select pg_try_advisory_lock(hashtextextended(%s, 0))", (f"groundtutor:import:{document_id}",)
    ).fetchone()
    if locked is None or not locked[0]:
        raise error_response(409, "import_running", "Preparation is running. Try again in a moment.")


def _transcribe_scan_pages(
    db: psycopg.Connection,
    client,
    *,
    document_id: UUID,
    owner_id: UUID,
    source: bytes,
    pages: list[int],
) -> None:
    """Render and transcribe scan pages, persisting one review row per page.

    Each page commits independently so interrupted runs resume without
    repeating model calls. Render and transcription failures mark the page
    failed; pixel-blank renders are skipped silently like text blanks.
    """
    existing_rows = {
        row.page_number: row
        for row in indexing.list_review_pages(
            conn=db, document_id=document_id, owner_id=owner_id
        )
    }
    for page_number in pages:
        existing = existing_rows.get(page_number)
        if existing is not None and existing.status in ("confirmed", "skipped", "needs_review"):
            continue
        try:
            image = render_page(source, page_number)
        except OcrError:
            indexing.save_review_draft(
                db, document_id=document_id, owner_id=owner_id, page_number=page_number,
                draft_text=existing.draft_text if existing else "",
                uncertain_spans=list(existing.uncertain_spans) if existing else [],
                status="failed",
            )
            continue
        if is_blank_render(image):
            continue
        try:
            proposal = transcribe_and_validate(client, image)
        except OcrError as error:
            if error.code == "scan_unavailable":
                raise
            indexing.save_review_draft(
                db, document_id=document_id, owner_id=owner_id, page_number=page_number,
                draft_text=existing.draft_text if existing else "",
                uncertain_spans=list(existing.uncertain_spans) if existing else [],
                status="failed",
            )
            continue
        indexing.save_review_draft(
            db, document_id=document_id, owner_id=owner_id, page_number=page_number,
            draft_text=proposal.text,
            uncertain_spans=[(span.start, span.end) for span in proposal.uncertain_spans],
        )


def _prepare_pdf_source(
    db: psycopg.Connection,
    key: str,
    model: str,
    owner: UUID,
    document: Document,
    source: bytes,
    ocr_client=None,
):
    """Extract a PDF, routing textless pages through learner review.

    Returns ``None`` when review pages are still outstanding (the caller then
    parks the document in ``needs_review``). Otherwise returns the merged
    ingestion result of text-layer pieces plus confirmed OCR text.
    """
    plans = plan_pdf_pages(source)
    scan_pages = [plan.page_number for plan in plans if plan.kind == "scan"]
    if not scan_pages:
        chunks: list[IngestionChunk] = []
        total_chars = 0
        for plan in plans:
            if not plan.text:
                continue
            if total_chars + len(plan.text) > MAX_PDF_TEXT_CHARS:
                raise IngestionError(
                    "pdf_too_large",
                    "This PDF holds too much text to process. Paste the relevant sections instead.",
                )
            total_chars += len(plan.text)
            for piece in split_long_unit(plan.text, MAX_CHUNK_CHARS):
                chunks.append(
                    IngestionChunk(ordinal=len(chunks), content=piece, page_number=plan.page_number)
                )
        if not chunks:
            raise IngestionError(
                "pdf_no_text",
                "No readable text was found in this PDF. Try a text-based PDF or paste the text instead.",
            )
        return IngestionResult(kind="pdf", chunks=tuple(chunks))
    if len(scan_pages) > MAX_OCR_PAGES:
        raise OcrError(
            "scan_too_many_pages",
            f"This PDF needs text recognition on {len(scan_pages)} pages, "
            f"above the limit of {MAX_OCR_PAGES}. Use a smaller file.",
        )
    scope = {"document_id": document.id, "owner_id": owner}
    _transcribe_scan_pages(
        db, ocr_client or MetaSparkOcrClient(api_key=key, model=model),
        document_id=document.id, owner_id=owner, source=source, pages=scan_pages,
    )
    if indexing.unresolved_review_pages(db, **scope):
        return None
    text_units: list[tuple[int, list[str]]] = []
    total_chars = 0
    for plan in plans:
        if plan.kind != "text" or plan.text is None:
            continue
        if total_chars + len(plan.text) > MAX_PDF_TEXT_CHARS:
            raise IngestionError(
                "pdf_too_large",
                "This PDF holds too much text to process. Paste the relevant sections instead.",
            )
        total_chars += len(plan.text)
        text_units.append((plan.page_number, split_long_unit(plan.text, MAX_CHUNK_CHARS)))
    confirmed = indexing.confirmed_review_units(db, **scope)
    return merge_page_chunks(text_units, confirmed_chunks(confirmed))


def prepare_document(
    db: psycopg.Connection,
    key: str,
    model: str,
    owner: UUID,
    document: Document,
    source: bytes | str,
    *,
    ocr_client=None,
) -> Document:
    scope = {"document_id": document.id, "owner_id": owner}
    # Session lock releases on connection close, so a crashed import can be resumed.
    locked = db.execute(
        "select pg_try_advisory_lock(hashtextextended(%s, 0))", (f"groundtutor:import:{document.id}",)
    ).fetchone()
    if locked is None or not locked[0]:
        raise error_response(409, "import_running", "This material is already being prepared.")
    row = db.execute(
        "select status from public.documents where id = %s and owner_id = %s",
        (document.id, owner),
    ).fetchone()
    if row is None:
        raise error_response(404, "document_missing", "Document not found.")
    status = row[0]
    if status == "ready":
        return document.model_copy(update={"status": "ready"})
    indexing.set_document_status(db, **scope, status="processing", expected_from=status)
    try:
        if isinstance(source, bytes):
            result = _prepare_pdf_source(db, key, model, owner, document, source, ocr_client)
            if result is None:
                indexing.set_document_status(db, **scope, status="needs_review", expected_from="processing")
                return document.model_copy(update={"status": "needs_review"})
        elif document.kind == "text":
            result = ingest_notes_text(source)
        else:
            result = asyncio.run(ingest_url(source))
        source = ""
        trim_heap()
        encoder = get_encoder()
        with quantized_memory_lock:
            windows = build_windows(list(result.chunks), tokenizer=window_tokenizer())
            del result
            embeddings = encoder.embed_passages([w.content for w in windows])
        chunk_ids = indexing.index_document_chunks(
            db, **scope, windows=windows, embeddings=embeddings
        )
        del embeddings
        # Spread the topic prompt across the source while bounding prompt size.
        count = min(24, len(windows))
        indices = [i * (len(windows) - 1) // max(1, count - 1) for i in range(count)]
        contexts = [
            TopicContext(
                chunk_id=chunk_ids[i],
                locator=f"Page {windows[i].page_number}" if windows[i].page_number is not None
                else f"Paragraph {windows[i].paragraph_number}",
                content=windows[i].content[:2400],
            )
            for i in indices
        ]
        topics = extract_topics(contexts, client=MetaSparkClient(api_key=key, model=model))
        if not topics:
            raise RetrievalError("topic_failed", "No study topics were found. Try adding more material.")
        indexing.store_topics(db, **scope, topics=topics)
        indexing.set_document_status(db, **scope, status="ready", expected_from="processing")
    except Exception:
        indexing.set_document_status(db, **scope, status="failed", expected_from="processing")
        raise
    return document.model_copy(update={"status": "ready"})


def decide_review_page(
    db: psycopg.Connection,
    key: str,
    model: str,
    owner: UUID,
    document_id: UUID,
    page_number: int,
    decision: str,
    text: str | None,
) -> ReviewPage:
    """Apply a learner confirm/skip decision; blocked while preparing."""
    _guard_idle(db, document_id)
    row = indexing.decide_review_page(
        db, document_id=document_id, owner_id=owner,
        page_number=page_number, decision=decision, text=text,
    )
    return indexing.project_review_page(row)


def retry_review_page(
    db: psycopg.Connection,
    key: str,
    model: str,
    owner: UUID,
    document_id: UUID,
    page_number: int,
    source: bytes,
    *,
    ocr_client=None,
) -> ReviewPage:
    """Re-run transcription for one undecided review page."""
    _guard_idle(db, document_id)
    rows = {
        row.page_number: row
        for row in indexing.list_review_pages(
            conn=db, document_id=document_id, owner_id=owner
        )
    }
    current = rows.get(page_number)
    if current is None:
        raise OcrError("review_invalid", "This review page no longer exists.")
    if current.status in ("confirmed", "skipped"):
        return indexing.project_review_page(current)
    try:
        image = render_page(source, page_number)
    except OcrError:
        updated = indexing.save_review_draft(
            db, document_id=document_id, owner_id=owner, page_number=page_number,
            draft_text=current.draft_text, uncertain_spans=list(current.uncertain_spans),
            status="failed",
        )
        return indexing.project_review_page(updated)
    if is_blank_render(image):
        updated = indexing.save_review_draft(
            db, document_id=document_id, owner_id=owner, page_number=page_number,
            draft_text="", uncertain_spans=[],
        )
        return indexing.project_review_page(updated)
    try:
        proposal = transcribe_and_validate(
            ocr_client or MetaSparkOcrClient(api_key=key, model=model), image
        )
    except OcrError as error:
        if error.code == "scan_unavailable":
            raise
        updated = indexing.save_review_draft(
            db, document_id=document_id, owner_id=owner, page_number=page_number,
            draft_text=current.draft_text, uncertain_spans=list(current.uncertain_spans),
            status="failed",
        )
        return indexing.project_review_page(updated)
    updated = indexing.save_review_draft(
        db, document_id=document_id, owner_id=owner, page_number=page_number,
        draft_text=proposal.text,
        uncertain_spans=[(span.start, span.end) for span in proposal.uncertain_spans],
    )
    return indexing.project_review_page(updated)


def create_question(
    db: psycopg.Connection, key: str, model: str, owner: UUID, data: QuestionRequest,
    *, now: datetime | None = None,
) -> Question:
    return indexing.create_question(
        db, owner_id=owner, **data.model_dump(), now=now,
        client=MetaSparkQuestionClient(api_key=key, model=model),
    )


def grade_attempt(
    db: psycopg.Connection, key: str, model: str, owner: UUID, data: AttemptRequest,
    *, now: datetime | None = None,
) -> Attempt:
    return indexing.grade_attempt(
        db, owner_id=owner, **data.model_dump(), now=now,
        client=MetaSparkGradingClient(api_key=key, model=model),
    )


def ask(
    db: psycopg.Connection, key: str, model: str, owner: UUID, data: AskRequest
) -> AskResult:
    return indexing.answer_document_question(
        db, get_encoder(), owner_id=owner, **data.model_dump(), client=MetaSparkQAClient(api_key=key, model=model)
    )


def transcribe_answer(
    db: psycopg.Connection,
    key: str,
    model: str,
    owner: UUID,
    document_id: UUID,
    audio: bytes,
    language: str,
    *,
    voice_client=None,
) -> Transcript:
    """Transcribe one spoken answer without persisting anything.

    Re-checks that the owned document is still ready, validates the clip,
    and returns bounded text for learner review. Audio never touches the
    database, Storage, or logs.
    """
    row = db.execute(
        "select status from public.documents where id = %s and owner_id = %s",
        (document_id, owner),
    ).fetchone()
    if row is None:
        raise error_response(404, "document_missing", "Document not found.")
    if row[0] != "ready":
        raise error_response(409, "document_not_ready", "Prepare this document before starting a study session.")
    text = transcribe_audio(
        voice_client or MetaVoiceClient(api_key=key), audio=audio, language=language
    )
    return Transcript(text=text)
