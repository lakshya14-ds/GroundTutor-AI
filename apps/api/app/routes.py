import asyncio
from contextlib import suppress
from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app import tutor
from app.contracts import (
    AskRequest,
    AskResult,
    Attempt,
    AttemptRequest,
    AuthConfig,
    Document,
    DocumentInput,
    Mastery,
    PdfDocument,
    PhotoDocument,
    Question,
    QuestionRequest,
    Review,
    ReviewConfirm,
    ReviewPage,
    ReviewSpan,
    ReviewState,
    Session,
    SourceChunk,
    TextDocument,
    Topic,
    TranscribeRequest,
    Transcript,
    TutorError,
)
from app.limits import enforce_rate_limit
from app.ocr import OcrError, photo_to_pdf, render_page
from app.reviews import ensure_utc, interval_for_stage, is_review_due, utc_now
from app.supabase import (
    BUCKET,
    CurrentLearner,
    ensure_success,
    parse_json,
    require_rate_limit,
    upstream,
)

router = APIRouter()
DOCUMENT_COLUMNS = "id,title,kind,status,created_at"
TUTOR_ERRORS = {409: {"model": TutorError}, 429: {"model": TutorError}, 503: {"model": TutorError}}


async def select_owned(learner: CurrentLearner, table: str, select: str, **filters: str) -> list[dict]:
    response = await upstream(
        learner.client, "GET", f"/rest/v1/{table}", params=learner.scoped(select=select, **filters)
    )
    return parse_json(ensure_success(response), expect=list)


async def find_document(learner: CurrentLearner, document_id: UUID) -> Document:
    rows = await select_owned(learner, "documents", DOCUMENT_COLUMNS, id=f"eq.{document_id}")
    if not rows:
        raise HTTPException(404, "Document not found")
    return Document.model_validate(rows[0])


async def remove_pdf(learner: CurrentLearner, document_id: UUID) -> None:
    response = await upstream(
        learner.client, "DELETE", f"/storage/v1/object/{BUCKET}",
        json={"prefixes": [learner.pdf_path(document_id)]},
    )
    ensure_success(response)


async def remove_document_row(learner: CurrentLearner, document_id: UUID) -> None:
    response = await upstream(
        learner.client, "DELETE", "/rest/v1/documents",
        params=learner.scoped(id=f"eq.{document_id}", select="id"),
        headers={"Prefer": "return=representation"},
    )
    if not parse_json(ensure_success(response), expect=list):
        raise HTTPException(409, "Document changed before deletion; retry the delete request")


@router.get("/auth/session", tags=["auth"])
async def get_session(learner: CurrentLearner) -> Session:
    return learner.session


@router.get("/auth/config", tags=["auth"])
async def auth_config(request: Request) -> AuthConfig:
    enforce_rate_limit(request, "public_config")
    settings = request.app.state.settings
    if not (settings.supabase_url and settings.supabase_publishable_key):
        raise HTTPException(503, "The study workspace is temporarily unavailable.")
    return AuthConfig(
        supabase_url=settings.supabase_url, supabase_publishable_key=settings.supabase_publishable_key
    )


@router.post(
    "/documents",
    status_code=201,
    dependencies=[require_rate_limit("documents_write")],
    tags=["documents"],
)
async def create_document(data: DocumentInput, learner: CurrentLearner) -> Document:
    document_id = uuid4()
    row = {"id": str(document_id), "title": data.title, "kind": data.kind}
    pdf = None
    if isinstance(data, PdfDocument):
        try:
            pdf = data.pdf_bytes()
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    elif isinstance(data, PhotoDocument):
        try:
            raw = data.photo_bytes()
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        try:
            pdf = await run_in_threadpool(photo_to_pdf, raw)
        except OcrError as error:
            raise HTTPException(422, error.public_message) from None
        # A photo is stored as a one-page private PDF so citations, review,
        # and deletion reuse the PDF path. Its page always needs OCR review.
        row["kind"] = "pdf"
    elif isinstance(data, TextDocument):
        row["source_text"] = data.text
    else:
        row["source_url"] = str(data.url)

    response = await upstream(
        learner.client, "POST", "/rest/v1/documents", params={"select": DOCUMENT_COLUMNS},
        headers={"Prefer": "return=representation"}, json=row,
    )
    rows = parse_json(ensure_success(response), expect=list)
    if not rows:
        raise HTTPException(502, "Supabase could not complete the request")
    document = Document.model_validate(rows[0])
    if pdf is not None:
        try:
            uploaded = await upstream(
                learner.client, "POST", f"/storage/v1/object/{BUCKET}/{learner.pdf_path(document_id)}",
                headers={"Content-Type": "application/pdf", "x-upsert": "false"}, content=pdf,
            )
            ensure_success(uploaded)
        except HTTPException:
            # Keep the row visible for owner cleanup if Storage cannot confirm deletion.
            with suppress(HTTPException):
                await remove_pdf(learner, document_id)
                await remove_document_row(learner, document_id)
            raise
    return document


@router.get("/documents", tags=["documents"])
async def list_documents(
    learner: CurrentLearner, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)
) -> list[Document]:
    rows = await select_owned(
        learner, "documents", DOCUMENT_COLUMNS, limit=str(limit), offset=str(offset), order="created_at.desc,id"
    )
    return [Document.model_validate(row) for row in rows]


@router.get("/documents/{document_id}", tags=["documents"])
async def get_document(document_id: UUID, learner: CurrentLearner) -> Document:
    return await find_document(learner, document_id)


def _topic_difficulty(row: dict) -> str:
    mastery = row.get("mastery")
    if isinstance(mastery, list):
        entry = mastery[0] if mastery else None
    elif isinstance(mastery, dict):
        entry = mastery
    else:
        entry = None
    difficulty = entry.get("difficulty") if isinstance(entry, dict) else None
    return difficulty if difficulty in ("easy", "medium", "hard") else "medium"


@router.get("/documents/{document_id}/topics", tags=["documents"])
async def get_topics(document_id: UUID, learner: CurrentLearner) -> list[Topic]:
    _, rows = await asyncio.gather(
        find_document(learner, document_id),
        select_owned(
            learner, "topics", "id,document_id,title,mastery(difficulty)", document_id=f"eq.{document_id}", order="title,id"
        ),
    )
    return [Topic.model_validate({**row, "difficulty": _topic_difficulty(row)}) for row in rows]


async def download_pdf(learner: CurrentLearner, document_id: UUID) -> bytes:
    response = await upstream(
        learner.client, "GET",
        f"/storage/v1/object/authenticated/{BUCKET}/{learner.pdf_path(document_id)}",
    )
    if response.status_code == 404:
        raise HTTPException(404, "The source PDF could not be found.")
    return ensure_success(response).content


@router.get(
    "/documents/{document_id}/pdf",
    dependencies=[require_rate_limit("media_read")],
    tags=["documents"],
)
async def get_pdf(document_id: UUID, learner: CurrentLearner) -> Response:
    document = await find_document(learner, document_id)
    if document.kind != "pdf":
        raise HTTPException(404, "This document has no PDF.")
    return Response(
        await download_pdf(learner, document_id), media_type="application/pdf",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/documents/{document_id}/chunks/{chunk_id}", tags=["documents"])
async def get_source_chunk(document_id: UUID, chunk_id: UUID, learner: CurrentLearner) -> SourceChunk:
    rows = await select_owned(
        learner, "chunks", "id,content,paragraph_number", document_id=f"eq.{document_id}", id=f"eq.{chunk_id}"
    )
    if not rows:
        raise HTTPException(404, "Source passage not found.")
    return SourceChunk.model_validate(rows[0])


def project_review_page(row: dict) -> ReviewPage:
    spans = []
    if isinstance(row.get("uncertain_spans"), list):
        for entry in row["uncertain_spans"]:
            if (
                isinstance(entry, dict)
                and isinstance(entry.get("start"), int)
                and isinstance(entry.get("end"), int)
                and 0 <= entry["start"] < entry["end"]
            ):
                spans.append(ReviewSpan(start=entry["start"], end=entry["end"]))
    return ReviewPage(
        page_number=row["page_number"],
        status=row["status"],
        draft_text=row.get("draft_text") or "",
        uncertain_spans=spans,
        confirmed_text=row.get("confirmed_text"),
    )


@router.get("/documents/{document_id}/review", tags=["documents"])
async def get_review(document_id: UUID, learner: CurrentLearner) -> ReviewState:
    _, rows = await asyncio.gather(
        find_document(learner, document_id),
        select_owned(
            learner, "ocr_pages", "page_number,status,draft_text,uncertain_spans,confirmed_text",
            document_id=f"eq.{document_id}", order="page_number.asc",
        ),
    )
    return ReviewState(
        document_id=document_id, pages=[project_review_page(row) for row in rows]
    )


@router.get(
    "/documents/{document_id}/review/{page_number}/image",
    dependencies=[require_rate_limit("media_read")],
    tags=["documents"],
)
async def get_review_image(
    document_id: UUID, page_number: Annotated[int, Path(ge=1)], learner: CurrentLearner,
) -> Response:
    document, rows = await asyncio.gather(
        find_document(learner, document_id),
        select_owned(
            learner, "ocr_pages", "page_number", document_id=f"eq.{document_id}", page_number=f"eq.{page_number}"
        ),
    )
    if document.kind != "pdf":
        raise HTTPException(404, "This document has no scanned pages.")
    if not rows:
        raise HTTPException(404, "Review page not found.")
    try:
        image = await run_in_threadpool(
            render_page, await download_pdf(learner, document_id), page_number
        )
    except OcrError as error:
        raise HTTPException(422, error.public_message) from None
    return Response(
        image.data, media_type=image.media_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/documents/{document_id}/review/{page_number}/confirm",
    dependencies=[require_rate_limit("review_write")],
    responses=TUTOR_ERRORS,
    tags=["documents"],
)
async def confirm_review_page(
    document_id: UUID, data: ReviewConfirm, page_number: Annotated[int, Path(ge=1)], learner: CurrentLearner,
) -> ReviewPage:
    await find_document(learner, document_id)
    return await run_in_threadpool(
        tutor.run, tutor.decide_review_page, learner.session.id,
        document_id, page_number, "confirm", data.text,
    )


@router.post(
    "/documents/{document_id}/review/{page_number}/skip",
    dependencies=[require_rate_limit("review_write")],
    responses=TUTOR_ERRORS,
    tags=["documents"],
)
async def skip_review_page(
    document_id: UUID, page_number: Annotated[int, Path(ge=1)], learner: CurrentLearner,
) -> ReviewPage:
    await find_document(learner, document_id)
    return await run_in_threadpool(
        tutor.run, tutor.decide_review_page, learner.session.id,
        document_id, page_number, "skip", None,
    )


@router.post(
    "/documents/{document_id}/review/{page_number}/retry",
    dependencies=[require_rate_limit("tutor_llm")],
    responses=TUTOR_ERRORS,
    tags=["documents"],
)
async def retry_review_page(
    document_id: UUID, page_number: Annotated[int, Path(ge=1)], learner: CurrentLearner,
) -> ReviewPage:
    document = await find_document(learner, document_id)
    if document.kind != "pdf":
        raise HTTPException(404, "This document has no scanned pages.")
    source = await download_pdf(learner, document_id)
    return await run_in_threadpool(
        tutor.run, tutor.retry_review_page, learner.session.id,
        document_id, page_number, source,
    )


@router.post(
    "/documents/{document_id}/prepare",
    dependencies=[require_rate_limit("documents_prepare")],
    responses=TUTOR_ERRORS,
    tags=["documents"],
)
async def prepare_document(document_id: UUID, learner: CurrentLearner) -> Document:
    rows = await select_owned(
        learner, "documents", DOCUMENT_COLUMNS + ",source_text,source_url", id=f"eq.{document_id}"
    )
    if not rows:
        raise HTTPException(404, "Document not found")
    document = Document.model_validate(rows[0])
    if document.status == "ready":
        return document
    if document.kind == "pdf":
        source = await download_pdf(learner, document_id)
    else:
        source = rows[0]["source_text" if document.kind == "text" else "source_url"]
    return await run_in_threadpool(tutor.run, tutor.prepare_document, learner.session.id, document, source)


@router.delete("/documents/{document_id}", status_code=204, tags=["documents"])
async def delete_document(document_id: UUID, learner: CurrentLearner) -> Response:
    document = await find_document(learner, document_id)
    if document.kind == "pdf":
        await remove_pdf(learner, document_id)
    await remove_document_row(learner, document_id)
    return Response(status_code=204)


@router.get("/mastery", tags=["practice"])
async def get_mastery(
    learner: CurrentLearner,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    document_id: UUID | None = None,
) -> list[Mastery]:
    filters = {"document_id": f"eq.{document_id}"} if document_id is not None else {}
    query = select_owned(
        learner, "mastery",
        "topic_id,document_id,low_score_count,graded_attempt_count,is_weak,difficulty,updated_at,topics!inner(title,documents!inner(title))",
        limit=str(limit), offset=str(offset), order="is_weak.desc,low_score_count.desc,updated_at.desc,topic_id",
        **filters,
    )
    if document_id is not None:
        _, rows = await asyncio.gather(find_document(learner, document_id), query)
    else:
        rows = await query
    return [
        Mastery.model_validate(
            dict(row, topic_title=row["topics"]["title"], document_title=row["topics"]["documents"]["title"])
        )
        for row in rows
    ]


def app_now(request: Request) -> datetime:
    clock = getattr(request.app.state, "clock", utc_now)
    return ensure_utc(clock())


@router.get("/reviews", tags=["practice"])
async def get_reviews(
    request: Request,
    learner: CurrentLearner,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    due_only: bool = False,
    document_id: UUID | None = None,
) -> list[Review]:
    now = app_now(request)
    filters: dict[str, str] = {}
    if document_id is not None:
        filters["document_id"] = f"eq.{document_id}"
    if due_only:
        filters["due_at"] = f"lte.{now.isoformat()}"
    query = select_owned(
        learner, "reviews",
        "topic_id,document_id,due_at,stage,topics!inner(title,documents!inner(title),mastery(difficulty))",
        limit=str(limit), offset=str(offset), order="due_at.asc,topic_id.asc",
        **filters,
    )
    if document_id is not None:
        _, rows = await asyncio.gather(find_document(learner, document_id), query)
    else:
        rows = await query
    reviews: list[Review] = []
    for row in rows:
        topic_meta = row["topics"]
        stage = row.get("stage") if row.get("stage") in (1, 2, 3) else 1
        validated = Review.model_validate(
            {
                "topic_id": row["topic_id"],
                "document_id": row["document_id"],
                "topic_title": topic_meta["title"],
                "document_title": topic_meta["documents"]["title"],
                "difficulty": _topic_difficulty(topic_meta),
                "stage": stage,
                "interval_days": interval_for_stage(stage),
                "due_at": row["due_at"],
                "is_due": False,
            }
        )
        reviews.append(validated.model_copy(update={"is_due": is_review_due(validated.due_at, now)}))
    return reviews


@router.post(
    "/questions",
    dependencies=[require_rate_limit("tutor_llm")],
    responses=TUTOR_ERRORS,
    tags=["practice"],
)
async def create_question(request: Request, data: QuestionRequest, learner: CurrentLearner) -> Question:
    rows, document = await asyncio.gather(
        select_owned(
            learner, "topics", "id", id=f"eq.{data.topic_id}", document_id=f"eq.{data.document_id}"
        ),
        find_document(learner, data.document_id),
    )
    if not rows:
        raise HTTPException(404, "Topic not found")
    require_ready(document)
    return await run_in_threadpool(tutor.run, tutor.create_question, learner.session.id, data, now=app_now(request))


@router.post(
    "/attempts",
    dependencies=[require_rate_limit("tutor_llm")],
    responses=TUTOR_ERRORS,
    tags=["practice"],
)
async def submit_attempt(request: Request, data: AttemptRequest, learner: CurrentLearner) -> Attempt:
    rows = await select_owned(learner, "questions", "id", id=f"eq.{data.question_id}")
    if not rows:
        raise HTTPException(404, "Question not found")
    return await run_in_threadpool(tutor.run, tutor.grade_attempt, learner.session.id, data, now=app_now(request))


@router.post(
    "/ask",
    dependencies=[require_rate_limit("tutor_llm")],
    responses=TUTOR_ERRORS,
    tags=["practice"],
)
async def ask(data: AskRequest, learner: CurrentLearner) -> AskResult:
    require_ready(await find_document(learner, data.document_id))
    return await run_in_threadpool(tutor.run, tutor.ask, learner.session.id, data)


def require_ready(document: Document) -> None:
    if document.status != "ready":
        raise tutor.error_response(409, "document_not_ready", "Prepare this document before starting a study session.")


@router.post(
    "/transcribe",
    dependencies=[require_rate_limit("transcribe")],
    responses=TUTOR_ERRORS,
    tags=["practice"],
)
async def transcribe(data: TranscribeRequest, learner: CurrentLearner) -> Transcript:
    require_ready(await find_document(learner, data.document_id))
    try:
        audio = data.audio_bytes()
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return await run_in_threadpool(
        tutor.run, tutor.transcribe_answer, learner.session.id, data.document_id, audio, data.language
    )
