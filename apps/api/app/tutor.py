"""Trusted workers called after the API verifies learner ownership."""

import asyncio
import os
from collections.abc import Callable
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
)
from app.grading import GradingError, MetaSparkGradingClient
from app.ingestion.models import IngestionError
from app.ingestion.service import ingest_notes_text, ingest_pdf_bytes, ingest_url
from app.qa import MetaSparkQAClient, QAError
from app.questions import MetaSparkQuestionClient, QuestionError
from app.retrieval.chunking import build_windows
from app.retrieval.embeddings import E5OnnxEncoder
from app.retrieval.errors import RetrievalError
from app.retrieval.tokenizer import E5WindowTokenizer
from app.smoke import DEFAULT_MODEL
from app.topics import MetaSparkClient, TopicContext, extract_topics

encoder_lock = Lock()


def error_response(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def run[T](operation: Callable[..., T], *args) -> T:
    dsn = os.getenv("DATABASE_URL")
    key = os.getenv("META_API_KEY")
    if not dsn or not key:
        raise error_response(503, "tutor_unavailable", "The tutor is temporarily unavailable.")
    try:
        with psycopg.connect(dsn, sslmode="require", connect_timeout=10, autocommit=True) as db:
            return operation(db, key, os.getenv("META_SPARK_MODEL") or DEFAULT_MODEL, *args)
    except (GradingError, QuestionError, QAError, RetrievalError, IngestionError) as error:
        status = 422
        if error.code in {"indexing_aborted", "grading_stale"}:
            status = 409
        elif error.code.endswith("_unavailable"):
            status = 503
        raise error_response(status, error.code, error.public_message) from None
    except psycopg.Error:
        raise error_response(503, "tutor_unavailable", "The tutor is temporarily unavailable.") from None


@cache
def load_encoder() -> E5OnnxEncoder:
    encoder = E5OnnxEncoder()
    _ = encoder.session, encoder.tokenizer
    return encoder


def get_encoder() -> E5OnnxEncoder:
    with encoder_lock:
        return load_encoder()


@cache
def window_tokenizer() -> E5WindowTokenizer:
    return E5WindowTokenizer(directory=get_encoder().directory)


def prepare_document(
    db: psycopg.Connection,
    key: str,
    model: str,
    owner: UUID,
    document: Document,
    source: bytes | str,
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
            result = ingest_pdf_bytes(source)
        elif document.kind == "text":
            result = ingest_notes_text(source)
        else:
            result = asyncio.run(ingest_url(source))
        encoder = get_encoder()
        windows = build_windows(list(result.chunks), tokenizer=window_tokenizer())
        chunk_ids = indexing.index_document_chunks(
            db, **scope, windows=windows, embeddings=encoder.embed_passages([w.content for w in windows])
        )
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


def create_question(
    db: psycopg.Connection, key: str, model: str, owner: UUID, data: QuestionRequest
) -> Question:
    return indexing.create_question(
        db, owner_id=owner, **data.model_dump(), client=MetaSparkQuestionClient(api_key=key, model=model)
    )


def grade_attempt(
    db: psycopg.Connection, key: str, model: str, owner: UUID, data: AttemptRequest
) -> Attempt:
    return indexing.grade_attempt(
        db, owner_id=owner, **data.model_dump(), client=MetaSparkGradingClient(api_key=key, model=model)
    )


def ask(
    db: psycopg.Connection, key: str, model: str, owner: UUID, data: AskRequest
) -> AskResult:
    return indexing.answer_document_question(
        db, get_encoder(), owner_id=owner, **data.model_dump(), client=MetaSparkQAClient(api_key=key, model=model)
    )
