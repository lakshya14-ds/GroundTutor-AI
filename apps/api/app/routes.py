from contextlib import suppress
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Response

from app.contracts import (
    AskRequest,
    AskResult,
    Attempt,
    AttemptRequest,
    Document,
    DocumentInput,
    FeatureUnavailable,
    Mastery,
    PdfDocument,
    Question,
    QuestionRequest,
    Review,
    Session,
    TextDocument,
    Topic,
    TranscribeRequest,
    Transcript,
)
from app.supabase import BUCKET, CurrentLearner, ensure_success, upstream

router = APIRouter()
DOCUMENT_COLUMNS = "id,title,kind,status,created_at"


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


@router.delete("/documents/{document_id}", status_code=204, tags=["documents"])
async def delete_document(document_id: UUID, learner: CurrentLearner) -> Response:
    document = await find_document(learner, document_id)
    if document.kind == "pdf":
        await remove_pdf(learner, document_id)
    await remove_document_row(learner, document_id)
    return Response(status_code=204)


@router.get("/mastery", tags=["practice"])
async def get_mastery(
    learner: CurrentLearner, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)
) -> list[Mastery]:
    rows = await select_owned(
        learner, "mastery", "topic_id,document_id,low_score_count,is_weak,updated_at",
        limit=str(limit), offset=str(offset), order="updated_at.desc,topic_id",
    )
    return [Mastery.model_validate(row) for row in rows]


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


@router.post("/questions", responses={501: {"model": FeatureUnavailable}}, tags=["practice"])
async def create_question(data: QuestionRequest, learner: CurrentLearner) -> Question:
    rows = await select_owned(
        learner, "topics", "id", id=f"eq.{data.topic_id}", document_id=f"eq.{data.document_id}"
    )
    if not rows:
        raise HTTPException(404, "Topic not found")
    raise upcoming("Question generation")


@router.post("/attempts", responses={501: {"model": FeatureUnavailable}}, tags=["practice"])
async def submit_attempt(data: AttemptRequest, learner: CurrentLearner) -> Attempt:
    rows = await select_owned(learner, "questions", "id", id=f"eq.{data.question_id}")
    if not rows:
        raise HTTPException(404, "Question not found")
    raise upcoming("Answer grading")


@router.post("/ask", responses={501: {"model": FeatureUnavailable}}, tags=["practice"])
async def ask(data: AskRequest, learner: CurrentLearner) -> AskResult:
    await find_document(learner, data.document_id)
    raise upcoming("Source-grounded Q&A")


@router.post("/transcribe", responses={501: {"model": FeatureUnavailable}}, tags=["practice"])
async def transcribe(data: TranscribeRequest, learner: CurrentLearner) -> Transcript:
    await find_document(learner, data.document_id)
    raise upcoming("Transcription")
