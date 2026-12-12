from contextlib import suppress
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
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
    FeatureUnavailable,
    Mastery,
    PdfDocument,
    Question,
    QuestionRequest,
    Review,
    Session,
    SourceChunk,
    TextDocument,
    Topic,
    TranscribeRequest,
    Transcript,
    TutorError,
)
from app.supabase import BUCKET, CurrentLearner, ensure_success, upstream

router = APIRouter()
DOCUMENT_COLUMNS = "id,title,kind,status,created_at"
TUTOR_ERRORS = {409: {"model": TutorError}, 503: {"model": TutorError}}


async def select_owned(learner: CurrentLearner, table: str, select: str, **filters: str) -> list[dict]:
    response = await upstream(
        learner.client, "GET", f"/rest/v1/{table}", params=learner.scoped(select=select, **filters)
    )
    return ensure_success(response).json()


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
    if not ensure_success(response).json():
        raise HTTPException(409, "Document changed before deletion; retry the delete request")


@router.get("/auth/session", tags=["auth"])
async def get_session(learner: CurrentLearner) -> Session:
    return learner.session


@router.get("/auth/config", tags=["auth"])
async def auth_config(request: Request) -> AuthConfig:
    settings = request.app.state.settings
    if not (settings.supabase_url and settings.supabase_publishable_key):
        raise HTTPException(503, "The study workspace is temporarily unavailable.")
    return AuthConfig(
        supabase_url=settings.supabase_url, supabase_publishable_key=settings.supabase_publishable_key
    )


@router.post("/documents", status_code=201, tags=["documents"])
async def create_document(data: DocumentInput, learner: CurrentLearner) -> Document:
    document_id = uuid4()
    row = {"id": str(document_id), "title": data.title, "kind": data.kind}
    pdf = None
    if isinstance(data, PdfDocument):
        try:
            pdf = data.pdf_bytes()
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    elif isinstance(data, TextDocument):
        row["source_text"] = data.text
    else:
        row["source_url"] = str(data.url)

    response = await upstream(
        learner.client, "POST", "/rest/v1/documents", params={"select": DOCUMENT_COLUMNS},
        headers={"Prefer": "return=representation"}, json=row,
    )
    document = Document.model_validate(ensure_success(response).json()[0])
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


@router.get("/documents/{document_id}/topics", tags=["documents"])
async def get_topics(document_id: UUID, learner: CurrentLearner) -> list[Topic]:
    await find_document(learner, document_id)
    rows = await select_owned(
        learner, "topics", "id,document_id,title", document_id=f"eq.{document_id}", order="title,id"
    )
    return [Topic.model_validate(row) for row in rows]


async def download_pdf(learner: CurrentLearner, document_id: UUID) -> bytes:
    response = await upstream(
        learner.client, "GET",
        f"/storage/v1/object/authenticated/{BUCKET}/{learner.pdf_path(document_id)}",
    )
    if response.status_code == 404:
        raise HTTPException(404, "The source PDF could not be found.")
    return ensure_success(response).content


@router.get("/documents/{document_id}/pdf", tags=["documents"])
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


@router.post("/documents/{document_id}/prepare", responses=TUTOR_ERRORS, tags=["documents"])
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
    filters = {}
    if document_id is not None:
        await find_document(learner, document_id)
        filters["document_id"] = f"eq.{document_id}"
    rows = await select_owned(
        learner, "mastery",
        "topic_id,document_id,low_score_count,graded_attempt_count,is_weak,updated_at,topics!inner(title,documents!inner(title))",
        limit=str(limit), offset=str(offset), order="is_weak.desc,low_score_count.desc,updated_at.desc,topic_id",
        **filters,
    )
    return [
        Mastery.model_validate(
            dict(row, topic_title=row["topics"]["title"], document_title=row["topics"]["documents"]["title"])
        )
        for row in rows
    ]


@router.get("/reviews", tags=["practice"])
async def get_reviews(
    learner: CurrentLearner, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)
) -> list[Review]:
    rows = await select_owned(
        learner, "reviews", "topic_id,document_id,due_at", limit=str(limit), offset=str(offset), order="due_at,topic_id"
    )
    return [Review.model_validate(row) for row in rows]


def upcoming(feature: str) -> HTTPException:
    return HTTPException(501, f"{feature} is scheduled for a later milestone")


@router.post("/questions", responses=TUTOR_ERRORS, tags=["practice"])
async def create_question(data: QuestionRequest, learner: CurrentLearner) -> Question:
    rows = await select_owned(
        learner, "topics", "id", id=f"eq.{data.topic_id}", document_id=f"eq.{data.document_id}"
    )
    if not rows:
        raise HTTPException(404, "Topic not found")
    require_ready(await find_document(learner, data.document_id))
    return await run_in_threadpool(tutor.run, tutor.create_question, learner.session.id, data)


@router.post("/attempts", responses=TUTOR_ERRORS, tags=["practice"])
async def submit_attempt(data: AttemptRequest, learner: CurrentLearner) -> Attempt:
    rows = await select_owned(learner, "questions", "id", id=f"eq.{data.question_id}")
    if not rows:
        raise HTTPException(404, "Question not found")
    return await run_in_threadpool(tutor.run, tutor.grade_attempt, learner.session.id, data)


@router.post("/ask", responses=TUTOR_ERRORS, tags=["practice"])
async def ask(data: AskRequest, learner: CurrentLearner) -> AskResult:
    require_ready(await find_document(learner, data.document_id))
    return await run_in_threadpool(tutor.run, tutor.ask, learner.session.id, data)


def require_ready(document: Document) -> None:
    if document.status != "ready":
        raise tutor.error_response(409, "document_not_ready", "Prepare this document before starting a study session.")


@router.post("/transcribe", responses={501: {"model": FeatureUnavailable}}, tags=["practice"])
async def transcribe(data: TranscribeRequest, learner: CurrentLearner) -> Transcript:
    await find_document(learner, data.document_id)
    raise upcoming("Transcription")
