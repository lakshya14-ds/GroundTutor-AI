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


DocumentInput = Annotated[TextDocument | UrlDocument | PdfDocument, Field(discriminator="kind")]


class Document(BaseModel):
    id: UUID
    title: str
    kind: Literal["pdf", "text", "url"]
    status: Literal["pending", "processing", "ready", "failed"]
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


class Mastery(BaseModel):
    topic_id: UUID
    document_id: UUID
    topic_title: str
    document_title: str
    low_score_count: int
    graded_attempt_count: int
    is_weak: bool
    updated_at: datetime


class Review(BaseModel):
    topic_id: UUID
    document_id: UUID
    due_at: datetime


class QuestionRequest(Input):
    document_id: UUID
    topic_id: UUID
    kind: QuestionKind
    language: Language = "en"


class Question(BaseModel):
    id: UUID
    document_id: UUID
    topic_id: UUID
    kind: QuestionKind
    language: Language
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


class TranscribeRequest(Input):
    document_id: UUID
    audio_base64: Annotated[str, StringConstraints(min_length=1, max_length=PDF_BASE64_LIMIT)]
    media_type: Literal["audio/webm", "audio/wav", "audio/mpeg"]
    language: Language = "en"


class Transcript(BaseModel):
    text: str


class FeatureUnavailable(BaseModel):
    detail: str


class TutorErrorDetail(BaseModel):
    code: str
    message: str


class TutorError(BaseModel):
    detail: TutorErrorDetail
