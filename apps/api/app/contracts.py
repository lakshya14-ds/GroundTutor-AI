import base64
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
)

PDF_LIMIT = 8 * 1024 * 1024
PDF_BASE64_LIMIT = 4 * ((PDF_LIMIT + 2) // 3)
REQUEST_LIMIT = PDF_BASE64_LIMIT + 8192

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Answer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]
Language = Literal["en", "hi"]
QuestionKind = Literal["causal", "counterfactual", "paraphrase", "error_diagnosis"]
Difficulty = Literal["easy", "medium", "hard"]
QuestionMode = Literal["practice", "review"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TextDocument(Input):
    title: Title
    kind: Literal["text"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100000)]


class UrlDocument(Input):
    title: Title
    kind: Literal["url"]
    url: HttpUrl

    @field_validator("url")
    @classmethod
    def no_url_credentials(cls, value: HttpUrl) -> HttpUrl:
        if value.username is not None or value.password is not None:
            raise ValueError("Source URLs cannot include credentials")
        return value


class PdfDocument(Input):
    title: Title
    kind: Literal["pdf"]
    content_base64: Annotated[str, StringConstraints(min_length=1, max_length=PDF_BASE64_LIMIT)]

    def pdf_bytes(self) -> bytes:
        try:
            data = base64.b64decode(self.content_base64, validate=True)
        except ValueError as error:
            raise ValueError("PDF content must be valid base64") from error
        if len(data) > PDF_LIMIT:
            raise ValueError("PDF exceeds the 8 MiB limit")
        if not data.startswith(b"%PDF-"):
            raise ValueError("Content does not have a PDF header")
        return data


class PhotoDocument(Input):
    title: Title
    kind: Literal["photo"]
    content_base64: Annotated[str, StringConstraints(min_length=1, max_length=PDF_BASE64_LIMIT)]

    def photo_bytes(self) -> bytes:
        try:
            data = base64.b64decode(self.content_base64, validate=True)
        except ValueError as error:
            raise ValueError("Photo content must be valid base64") from error
        if len(data) > PDF_LIMIT:
            raise ValueError("Photo exceeds the 8 MiB limit")
        return data


DocumentInput = Annotated[TextDocument | UrlDocument | PdfDocument | PhotoDocument, Field(discriminator="kind")]


class Document(BaseModel):
    id: UUID
    title: str
    kind: Literal["pdf", "text", "url"]
    status: Literal["pending", "processing", "needs_review", "ready", "failed"]
    created_at: datetime


class Session(BaseModel):
    id: UUID
    is_anonymous: bool


class AuthConfig(BaseModel):
    supabase_url: str
    supabase_publishable_key: str


class SourceChunk(BaseModel):
    id: UUID
    content: str
    paragraph_number: int | None


class Topic(BaseModel):
    id: UUID
    document_id: UUID
    title: str
    difficulty: Difficulty = "medium"


class Mastery(BaseModel):
    topic_id: UUID
    document_id: UUID
    topic_title: str
    document_title: str
    low_score_count: int
    graded_attempt_count: int
    is_weak: bool
    difficulty: Difficulty = "medium"
    updated_at: datetime


class Review(BaseModel):
    topic_id: UUID
    document_id: UUID
    topic_title: str = ""
    document_title: str = ""
    difficulty: Difficulty = "medium"
    stage: int = 1
    interval_days: int = 1
    due_at: datetime
    is_due: bool = False


class QuestionRequest(Input):
    document_id: UUID
    topic_id: UUID
    kind: QuestionKind
    language: Language = "en"
    mode: QuestionMode = "practice"


class Question(BaseModel):
    id: UUID
    document_id: UUID
    topic_id: UUID
    kind: QuestionKind
    language: Language
    difficulty: Difficulty = "medium"
    mode: QuestionMode = "practice"
    prompt: str


class AttemptRequest(Input):
    question_id: UUID
    answer: Answer


class Evidence(BaseModel):
    chunk_id: UUID
    quote: str
    page_number: int | None = None
    paragraph_number: int | None = None


class Attempt(BaseModel):
    id: UUID
    question_id: UUID
    score: float | None = Field(ge=0, le=100)
    feedback: str
    evidence: list[Evidence]


class AskRequest(Input):
    document_id: UUID
    question: Answer
    language: Language = "en"


class AskResult(BaseModel):
    status: Literal["answered", "outside_source"]
    answer: str
    evidence: list[Evidence]


AUDIO_LIMIT = 6 * 1024 * 1024


class TranscribeRequest(Input):
    document_id: UUID
    audio_base64: Annotated[str, StringConstraints(min_length=1, max_length=PDF_BASE64_LIMIT)]
    media_type: Literal["audio/wav"]
    language: Language = "en"

    def audio_bytes(self) -> bytes:
        try:
            data = base64.b64decode(self.audio_base64, validate=True)
        except ValueError as error:
            raise ValueError("Audio content must be valid base64") from error
        if len(data) > AUDIO_LIMIT:
            raise ValueError("Recording exceeds the 6 MiB limit")
        return data


class Transcript(BaseModel):
    text: str


class FeatureUnavailable(BaseModel):
    detail: str


class ReviewSpan(BaseModel):
    start: int
    end: int


class ReviewPage(BaseModel):
    page_number: int
    status: Literal["needs_review", "confirmed", "skipped", "failed"]
    draft_text: str
    uncertain_spans: list[ReviewSpan]
    confirmed_text: str | None


class ReviewState(BaseModel):
    document_id: UUID
    pages: list[ReviewPage]


class ReviewConfirm(Input):
    text: Annotated[str, StringConstraints(max_length=8000)]


class TutorErrorDetail(BaseModel):
    code: str
    message: str


class TutorError(BaseModel):
    detail: TutorErrorDetail
