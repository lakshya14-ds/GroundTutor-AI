"""Trusted indexing seam: chunk windows become scoped, embedded database rows.

These functions run with database credentials in a trusted worker or test
environment. They bind ownership from verified UUIDs,
persist each document's complete chunk set atomically, and keep deterministic
citation IDs so identical retries retain IDs. Concurrent deletion cannot
resurrect rows: writers lock the document row first and abort when it is gone,
and the composite foreign keys cascade leftover cleanup.

The preparation worker marks a document ``ready`` after storing its full
embedded chunk set, topics, and topic-to-chunk evidence mappings.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from psycopg import Connection
from psycopg import errors as pg_errors

from app.contracts import (
    AskResult,
    Attempt,
    Difficulty,
    Evidence,
    Question,
    QuestionMode,
    ReviewPage,
    ReviewSpan,
)
from app.grading import (
    GradedAnswer,
    GradingError,
    SavedCriterion,
    grade_answer,
)
from app.ocr import OcrError, OcrStatus, validate_confirmation
from app.qa import MAX_CONTEXT_CHARS as QA_MAX_CONTEXT_CHARS
from app.qa import answer_question
from app.questions import (
    DEFAULT_DIFFICULTY,
    MAX_CONTEXT_CHARS,
    MAX_CONTEXT_CHUNKS,
    MAX_RECENT_PROMPTS,
    GeneratedQuestion,
    QuestionContext,
    QuestionError,
    generate_question,
    is_duplicate_prompt,
)
from app.retrieval.chunking import RetrievalWindow, stable_chunk_id
from app.retrieval.embeddings import PassageEncoder
from app.retrieval.errors import RetrievalError
from app.retrieval.search import hybrid_search, lexical_candidates, vector_literal
from app.reviews import ReviewError, ensure_utc, is_review_due, utc_now
from app.topics import GroundedTopic

DocumentStatus = Literal["pending", "processing", "needs_review", "ready", "failed"]
TOPIC_NAMESPACE = uuid5(NAMESPACE_URL, "groundtutor.ai/topic/v1")
LEXICAL_EXPANSION_HITS = 4

_ABORTED_MESSAGE = "The source changed during processing. Retry the import."
_MISSING_MESSAGE = "The source document is no longer available."
_REVIEW_NOT_DUE_MESSAGE = "This topic does not have a due scheduled review right now."
_REVIEW_STALE_MESSAGE = "This scheduled review has already changed or been completed."
_LEVEL_UP: dict[Difficulty, Difficulty] = {"easy": "medium", "medium": "hard", "hard": "hard"}
_LEVEL_DOWN: dict[Difficulty, Difficulty] = {"hard": "medium", "medium": "easy", "easy": "easy"}


@dataclass(frozen=True)
class AdaptationState:
    """Topic adaptive difficulty state (pure mirror of database trigger state)."""

    difficulty: Difficulty = DEFAULT_DIFFICULTY
    high_streak: int = 0
    low_streak: int = 0


def apply_adaptation_step(
    state: AdaptationState,
    score: float | None,
    *,
    already_counted: bool = False,
) -> AdaptationState:
    """Advance adaptive difficulty state for one attempt (pure).

    Null scores and repeat scored attempts on a question leave difficulty and
    streaks unchanged. Two consecutive distinct scored attempts >= 80 raise the
    level; two consecutive < 60 lower it; 60..79 resets both streaks and holds.
    """
    if score is None or already_counted:
        return state
    if score >= 80:
        high = state.high_streak + 1
        if high >= 2:
            return AdaptationState(difficulty=_LEVEL_UP[state.difficulty], high_streak=0, low_streak=0)
        return AdaptationState(difficulty=state.difficulty, high_streak=high, low_streak=0)
    if score < 60:
        low = state.low_streak + 1
        if low >= 2:
            return AdaptationState(difficulty=_LEVEL_DOWN[state.difficulty], high_streak=0, low_streak=0)
        return AdaptationState(difficulty=state.difficulty, high_streak=0, low_streak=low)
    return AdaptationState(difficulty=state.difficulty, high_streak=0, low_streak=0)


def load_topic_difficulty(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    topic_id: UUID,
) -> Difficulty:
    """Read the persisted adaptive difficulty for an owned topic (defaults to medium)."""
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    if not isinstance(topic_id, UUID):
        raise TypeError("topic_id must be a UUID from the trusted context")
    row = conn.execute(
        """select difficulty from public.mastery
            where topic_id = %s and document_id = %s and owner_id = %s""",
        (topic_id, document_id, owner_id),
    ).fetchone()
    if row is not None and row[0] in ("easy", "medium", "hard"):
        return row[0]
    return DEFAULT_DIFFICULTY


def load_recent_prompts(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    topic_id: UUID,
    limit: int = MAX_RECENT_PROMPTS,
) -> list[str]:
    """Load recent saved question prompts for one owned document and topic."""
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    if not isinstance(topic_id, UUID):
        raise TypeError("topic_id must be a UUID from the trusted context")
    rows = conn.execute(
        """select prompt from public.questions
            where owner_id = %s and document_id = %s and topic_id = %s
            order by created_at desc, id desc
            limit %s""",
        (owner_id, document_id, topic_id, limit),
    ).fetchall()
    return [row[0] for row in rows]


def stable_topic_id(document_id: UUID, title: str) -> UUID:
    """Return the deterministic ID for one topic title in a document."""
    if not isinstance(document_id, UUID):
        raise TypeError("document_id must be a UUID")
    return uuid5(TOPIC_NAMESPACE, f"{document_id}:{title.casefold().strip()}")


def build_chunk_rows(
    windows: list[RetrievalWindow],
    embeddings: list[list[float]],
    *,
    document_id: UUID,
    owner_id: UUID,
) -> list[dict]:
    """Shape windows plus embeddings into ``public.chunks`` rows (pure)."""
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    if len(windows) != len(embeddings):
        raise ValueError("windows and embeddings must align one-to-one")
    if not windows:
        raise ValueError("at least one window is required")
    rows = []
    for window, embedding in zip(windows, embeddings, strict=True):
        rows.append(
            {
                "id": str(stable_chunk_id(document_id, window.ordinal, window.content)),
                "document_id": str(document_id),
                "owner_id": str(owner_id),
                "ordinal": window.ordinal,
                "page_number": window.page_number,
                "paragraph_number": window.paragraph_number,
                "content": window.content,
                "embedding": vector_literal(embedding),
            }
        )
    return rows


def _lock_document(conn: Connection, *, document_id: UUID, owner_id: UUID) -> None:
    row = conn.execute(
        "select id from public.documents where id = %s and owner_id = %s for update",
        (document_id, owner_id),
    ).fetchone()
    if row is None:
        raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)


def index_document_chunks(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    windows: list[RetrievalWindow],
    embeddings: list[list[float]],
) -> list[UUID]:
    """Store one document's complete embedded chunk set atomically.

    Commits on success, even when the caller already holds an open
    transaction (psycopg nests ``transaction()`` as a savepoint).
    """
    rows = build_chunk_rows(windows, embeddings, document_id=document_id, owner_id=owner_id)
    with conn.transaction():
        _lock_document(conn, document_id=document_id, owner_id=owner_id)
        conn.execute(
            "delete from public.chunks where document_id = %s and owner_id = %s",
            (document_id, owner_id),
        )
        params = [
            (
                row["id"],
                row["document_id"],
                row["owner_id"],
                row["ordinal"],
                row["page_number"],
                row["paragraph_number"],
                row["content"],
                row["embedding"],
            )
            for row in rows
        ]
        with conn.cursor() as cursor:
            cursor.executemany(
                """insert into public.chunks
                     (id, document_id, owner_id, ordinal, page_number, paragraph_number,
                      content, embedding)
                   values (%s, %s, %s, %s, %s, %s, %s, (%s)::extensions.vector)""",
                params,
            )
    conn.commit()
    return [UUID(row["id"]) for row in rows]


def set_document_status(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    status: DocumentStatus,
    expected_from: DocumentStatus,
) -> None:
    """Move one owned document between statuses with compare-and-swap."""
    if status not in ("pending", "processing", "needs_review", "ready", "failed"):
        raise ValueError("unknown status")
    if expected_from not in ("pending", "processing", "needs_review", "ready", "failed"):
        raise ValueError("unknown expected status")
    cursor = conn.execute(
        """update public.documents set status = %s
            where id = %s and owner_id = %s and status = %s""",
        (status, document_id, owner_id, expected_from),
    )
    conn.commit()
    if cursor.rowcount == 0:
        raise RetrievalError("indexing_aborted", _ABORTED_MESSAGE)


def store_topics(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    topics: list[GroundedTopic],
) -> list[UUID]:
    """Store one document's topics plus evidence mapping atomically.

    Commits on success, even when the caller already holds an open
    transaction (psycopg nests ``transaction()`` as a savepoint).
    """
    if not topics:
        raise ValueError("at least one topic is required")
    with conn.transaction():
        _lock_document(conn, document_id=document_id, owner_id=owner_id)
        conn.execute(
            "delete from public.topics where document_id = %s and owner_id = %s",
            (document_id, owner_id),
        )
        topic_ids: list[UUID] = []
        for topic in topics:
            topic_id = stable_topic_id(document_id, topic.title)
            topic_ids.append(topic_id)
            # Several verified quotes can point at the same stored topic-to-chunk relation.
            evidence_chunks = dict.fromkeys(chunk_id for chunk_id, _ in topic.evidence)
            conn.execute(
                "insert into public.topics (id, document_id, owner_id, title)"
                " values (%s, %s, %s, %s)",
                (topic_id, document_id, owner_id, topic.title),
            )
            try:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        """insert into public.topic_evidence
                             (topic_id, chunk_id, document_id, owner_id)
                           values (%s, %s, %s, %s)""",
                        [
                            (topic_id, chunk_id, document_id, owner_id)
                            for chunk_id in evidence_chunks
                        ],
                    )
            except Exception as error:
                raise RetrievalError("indexing_aborted", _ABORTED_MESSAGE) from error
    conn.commit()
    return topic_ids


def load_topic_context(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    topic_id: UUID,
) -> tuple[str, list[QuestionContext]]:
    """Load the topic title plus bounded, scoped evidence contexts.

    Starts with the topic's linked chunks in ordinal order. When fewer than
    two chunks are linked, adds up to four same-document lexical hits on the
    topic title. Caps the context at twelve chunks and 60,000 characters.
    """
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    if not isinstance(topic_id, UUID):
        raise TypeError("topic_id must be a UUID from the trusted context")
    topic = conn.execute(
        "select title from public.topics where id = %s and document_id = %s and owner_id = %s",
        (topic_id, document_id, owner_id),
    ).fetchone()
    if topic is None:
        raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
    rows = conn.execute(
        """select c.id, c.page_number, c.paragraph_number, c.content
             from public.topic_evidence e
             join public.chunks c on c.id = e.chunk_id
            where e.topic_id = %s and e.document_id = %s and e.owner_id = %s
              and c.document_id = %s and c.owner_id = %s
            order by c.ordinal asc""",
        (topic_id, document_id, owner_id, document_id, owner_id),
    ).fetchall()
    contexts = [
        QuestionContext(
            chunk_id=row[0], page_number=row[1], paragraph_number=row[2], content=row[3]
        )
        for row in rows
    ]
    if len(contexts) < 2:
        seen = {context.chunk_id for context in contexts}
        for chunk_id, _ in lexical_candidates(
            conn, owner_id=owner_id, document_id=document_id,
            query=topic[0], limit=LEXICAL_EXPANSION_HITS,
        ):
            if chunk_id in seen:
                continue
            row = conn.execute(
                """select id, page_number, paragraph_number, content
                     from public.chunks
                    where id = %s and document_id = %s and owner_id = %s""",
                (chunk_id, document_id, owner_id),
            ).fetchone()
            if row is not None:
                seen.add(chunk_id)
                contexts.append(
                    QuestionContext(
                        chunk_id=row[0], page_number=row[1],
                        paragraph_number=row[2], content=row[3],
                    )
                )
    bounded: list[QuestionContext] = []
    total_chars = 0
    for context in contexts:
        if len(bounded) >= MAX_CONTEXT_CHUNKS:
            break
        if total_chars + len(context.content) > MAX_CONTEXT_CHARS and bounded:
            break
        bounded.append(context)
        total_chars += len(context.content)
    return topic[0], bounded


def build_rubric_payload(question: GeneratedQuestion) -> dict:
    """Shape a validated rubric into the private stored JSON (pure)."""
    return {
        "version": "v1",
        "criteria": [
            {
                "id": criterion.id,
                "concept": criterion.concept,
                "weight": criterion.weight,
                "evidence": [
                    {
                        "chunk_id": str(item.chunk_id),
                        "quote": item.quote,
                        "page_number": item.page_number,
                        "paragraph_number": item.paragraph_number,
                    }
                    for item in criterion.evidence
                ],
            }
            for criterion in question.criteria
        ],
    }


def load_due_review_cycle(
    conn: Connection,
    *,
    owner_id: UUID,
    document_id: UUID,
    topic_id: UUID,
    now: datetime | None = None,
) -> UUID:
    """Return the active due review cycle ID or raise ``ReviewError``."""
    current = ensure_utc(now or utc_now())
    row = conn.execute(
        """select cycle_id, due_at
             from public.reviews
            where owner_id = %s and document_id = %s and topic_id = %s""",
        (owner_id, document_id, topic_id),
    ).fetchone()
    if row is None or not is_review_due(ensure_utc(row[1]), now=current):
        raise ReviewError("review_not_due", _REVIEW_NOT_DUE_MESSAGE)
    return row[0]


def store_question(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    topic_id: UUID,
    question: GeneratedQuestion,
    review_cycle_id: UUID | None = None,
    now: datetime | None = None,
) -> UUID:
    """Persist one public question plus its private rubric atomically.

    Re-locks the document, rechecks the topic and every cited chunk under the
    same owner and document, re-verifies any attached due review cycle under
    lock, then inserts both rows in one transaction. Any failure rolls back
    both rows. Commits on success, even when the caller already holds an open
    transaction.
    """
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    if not isinstance(topic_id, UUID):
        raise TypeError("topic_id must be a UUID from the trusted context")
    cited = [item.chunk_id for criterion in question.criteria for item in criterion.evidence]
    if not cited:
        raise ValueError("at least one cited chunk is required")
    if question.difficulty not in ("easy", "medium", "hard"):
        raise ValueError("unknown difficulty")
    question_id = uuid4()
    current = ensure_utc(now or utc_now()) if review_cycle_id is not None else None
    with conn.transaction():
        _lock_document(conn, document_id=document_id, owner_id=owner_id)
        topic = conn.execute(
            "select id from public.topics"
            " where id = %s and document_id = %s and owner_id = %s for update",
            (topic_id, document_id, owner_id),
        ).fetchone()
        if topic is None:
            raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
        if review_cycle_id is not None and current is not None:
            rev = conn.execute(
                """select cycle_id, due_at
                     from public.reviews
                    where owner_id = %s and document_id = %s and topic_id = %s
                    for update""",
                (owner_id, document_id, topic_id),
            ).fetchone()
            if (
                rev is None
                or rev[0] != review_cycle_id
                or not is_review_due(ensure_utc(rev[1]), now=current)
            ):
                raise ReviewError("review_not_due", _REVIEW_NOT_DUE_MESSAGE)
        existing = conn.execute(
            """select prompt from public.questions
                where owner_id = %s and document_id = %s and topic_id = %s
                order by created_at desc, id desc
                limit %s""",
            (owner_id, document_id, topic_id, MAX_RECENT_PROMPTS),
        ).fetchall()
        if is_duplicate_prompt(question.prompt, [row[0] for row in existing]):
            raise QuestionError(
                "question_abstained",
                "A new distinct question could not be written for this topic from the material.",
                ("duplicate prompt rejected before persistence",),
            )
        rows = conn.execute(
            "select id from public.chunks"
            " where id = any(%s) and document_id = %s and owner_id = %s",
            (cited, document_id, owner_id),
        ).fetchall()
        if {row[0] for row in rows} != set(cited):
            raise RetrievalError("indexing_aborted", _ABORTED_MESSAGE)
        conn.execute(
            """insert into public.questions
                 (id, document_id, owner_id, topic_id, kind, language, difficulty, prompt, review_cycle_id)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                question_id, document_id, owner_id, topic_id,
                question.kind, question.language, question.difficulty,
                question.prompt, review_cycle_id,
            ),
        )
        conn.execute(
            "insert into private.question_rubrics (question_id, rubric) values (%s, %s)",
            (question_id, json.dumps(build_rubric_payload(question))),
        )
    conn.commit()
    return question_id


def project_question(
    *,
    question_id: UUID,
    document_id: UUID,
    topic_id: UUID,
    kind: str,
    language: str,
    prompt: str,
    difficulty: str = DEFAULT_DIFFICULTY,
    mode: QuestionMode = "practice",
) -> Question:
    """Project stored values onto the public Question DTO (rubric excluded)."""
    return Question(
        id=question_id,
        document_id=document_id,
        topic_id=topic_id,
        kind=kind,  # type: ignore[arg-type]
        language=language,  # type: ignore[arg-type]
        difficulty=difficulty,  # type: ignore[arg-type]
        mode=mode,
        prompt=prompt,
    )


def create_question(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    topic_id: UUID,
    kind: str,
    language: str,
    mode: QuestionMode = "practice",
    now: datetime | None = None,
    client,
) -> Question:
    """Generate, verify, and persist one question through the trusted seam.

    Selects difficulty from persisted topic mastery on the server, loads
    scoped topic evidence and recent saved prompts, attaches an active due
    review cycle when ``mode == 'review'``, generates with bounded retry,
    abstains on insufficient or exhausted material, and returns the public DTO.
    Nothing is persisted until validated, distinct, and verified.
    """
    if mode not in ("practice", "review"):
        raise ValueError("unknown question mode")
    _, contexts = load_topic_context(
        conn, document_id=document_id, owner_id=owner_id, topic_id=topic_id
    )
    if not contexts:
        raise QuestionError(
            "question_abstained", "There is not enough material for a question."
        )
    review_cycle_id = (
        load_due_review_cycle(
            conn, owner_id=owner_id, document_id=document_id, topic_id=topic_id, now=now
        )
        if mode == "review"
        else None
    )
    difficulty = load_topic_difficulty(
        conn, document_id=document_id, owner_id=owner_id, topic_id=topic_id
    )
    recent_prompts = load_recent_prompts(
        conn, document_id=document_id, owner_id=owner_id, topic_id=topic_id
    )
    generated = generate_question(
        contexts,
        kind=kind,
        language=language,
        difficulty=difficulty,
        recent_prompts=recent_prompts,
        client=client,
    )
    question_id = store_question(
        conn, document_id=document_id, owner_id=owner_id, topic_id=topic_id,
        question=generated, review_cycle_id=review_cycle_id, now=now,
    )
    return project_question(
        question_id=question_id,
        document_id=document_id,
        topic_id=topic_id,
        kind=generated.kind,
        language=generated.language,
        difficulty=generated.difficulty,
        mode=mode,
        prompt=generated.prompt,
    )


@dataclass(frozen=True)
class GradableQuestion:
    """Owned question plus validated rubric and reloaded evidence."""

    question_id: UUID
    document_id: UUID
    topic_id: UUID
    kind: str
    language: str
    prompt: str
    criteria: list[SavedCriterion]
    contexts: dict[UUID, QuestionContext]
    review_cycle_id: UUID | None = None


_STALE_MESSAGE = "This question can no longer be graded against its source."


def _validate_stored_rubric(rubric: object) -> list[dict]:
    if not isinstance(rubric, dict) or rubric.get("version") != "v1":
        raise GradingError("grading_stale", _STALE_MESSAGE)
    criteria = rubric.get("criteria")
    if not isinstance(criteria, list) or not 2 <= len(criteria) <= 6:
        raise GradingError("grading_stale", _STALE_MESSAGE)
    seen: set[str] = set()
    total = 0
    for entry in criteria:
        if not isinstance(entry, dict):
            raise GradingError("grading_stale", _STALE_MESSAGE)
        criterion_id = entry.get("id")
        concept = entry.get("concept")
        weight = entry.get("weight")
        evidence = entry.get("evidence")
        if (
            not isinstance(criterion_id, str)
            or not criterion_id.strip()
            or criterion_id in seen
            or not isinstance(concept, str)
            or not concept.strip()
            or not isinstance(weight, int)
            or isinstance(weight, bool)
            or weight < 1
            or not isinstance(evidence, list)
            or not evidence
        ):
            raise GradingError("grading_stale", _STALE_MESSAGE)
        seen.add(criterion_id)
        total += weight
        for item in evidence:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("chunk_id"), str)
                or not isinstance(item.get("quote"), str)
                or not item["quote"].strip()
            ):
                raise GradingError("grading_stale", _STALE_MESSAGE)
            try:
                UUID(item["chunk_id"])
            except ValueError:
                raise GradingError("grading_stale", _STALE_MESSAGE) from None
    if total != 100:
        raise GradingError("grading_stale", _STALE_MESSAGE)
    return criteria


def load_gradable(
    conn: Connection,
    *,
    owner_id: UUID,
    question_id: UUID,
    now: datetime | None = None,
) -> GradableQuestion:
    """Load the owned question, private rubric, and revalidated evidence.

    Scopes everything by learner and document, reloads cited chunks from
    current canonical text, validates any attached scheduled review cycle is
    still current and due, and takes locators from trusted records. Missing,
    stale, or inconsistent state raises a typed failure with no score.
    """
    if not isinstance(owner_id, UUID) or not isinstance(question_id, UUID):
        raise TypeError("owner_id and question_id must be UUIDs from the trusted context")
    row = conn.execute(
        """select id, document_id, topic_id, kind, language, prompt, review_cycle_id
             from public.questions where id = %s and owner_id = %s""",
        (question_id, owner_id),
    ).fetchone()
    if row is None:
        raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
    review_cycle_id = row[6]
    if review_cycle_id is not None:
        current = ensure_utc(now or utc_now())
        rev = conn.execute(
            """select cycle_id, due_at
                 from public.reviews
                where owner_id = %s and document_id = %s and topic_id = %s""",
            (owner_id, row[1], row[2]),
        ).fetchone()
        if (
            rev is None
            or rev[0] != review_cycle_id
            or not is_review_due(ensure_utc(rev[1]), now=current)
        ):
            raise ReviewError("review_stale", _REVIEW_STALE_MESSAGE)
    rubric_row = conn.execute(
        "select rubric from private.question_rubrics where question_id = %s",
        (question_id,),
    ).fetchone()
    if rubric_row is None:
        raise GradingError("grading_stale", _STALE_MESSAGE)
    entries = _validate_stored_rubric(rubric_row[0])
    cited = [UUID(item["chunk_id"]) for entry in entries for item in entry["evidence"]]
    chunks = conn.execute(
        """select id, page_number, paragraph_number, content from public.chunks
            where id = any(%s) and document_id = %s and owner_id = %s""",
        (cited, row[1], owner_id),
    ).fetchall()
    by_id = {chunk[0]: chunk for chunk in chunks}
    if set(by_id) != set(cited):
        raise GradingError("grading_stale", _STALE_MESSAGE)
    criteria: list[SavedCriterion] = []
    contexts: dict[UUID, QuestionContext] = {}
    for entry in entries:
        evidence: list[tuple[UUID, str]] = []
        for item in entry["evidence"]:
            chunk_id = UUID(item["chunk_id"])
            quote = item["quote"].strip()
            chunk = by_id[chunk_id]
            if quote not in chunk[3]:
                raise GradingError("grading_stale", _STALE_MESSAGE)
            evidence.append((chunk_id, quote))
            contexts.setdefault(
                chunk_id,
                QuestionContext(
                    chunk_id=chunk_id, page_number=chunk[1],
                    paragraph_number=chunk[2], content=chunk[3],
                ),
            )
        criteria.append(
            SavedCriterion(
                id=entry["id"], concept=entry["concept"].strip(),
                weight=entry["weight"], evidence=tuple(evidence),
            )
        )
    return GradableQuestion(
        question_id=row[0], document_id=row[1], topic_id=row[2], kind=row[3],
        language=row[4], prompt=row[5], criteria=criteria, contexts=contexts,
        review_cycle_id=review_cycle_id,
    )


def build_feedback_payload(graded: GradedAnswer) -> dict:
    """Shape a validated outcome into the learner-safe stored JSON (pure)."""
    evidence: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for grade in graded.grades:
        for item in grade.evidence:
            key = (str(item.chunk_id), item.quote)
            if key in seen:
                continue
            seen.add(key)
            evidence.append(
                {
                    "chunk_id": str(item.chunk_id),
                    "quote": item.quote,
                    "page_number": item.page_number,
                    "paragraph_number": item.paragraph_number,
                }
            )
    return {"version": "v1", "summary": graded.feedback, "evidence": evidence}


def store_attempt(
    conn: Connection,
    *,
    owner_id: UUID,
    question_id: UUID,
    document_id: UUID,
    answer: str,
    graded: GradedAnswer,
    now: datetime | None = None,
) -> UUID:
    """Persist one validated attempt atomically; rechecks evidence first.

    Re-locks the document, topic, question, and any scheduled review cycle
    in strict lock order, rechecks every cited chunk ID and quote against
    current canonical text, then inserts the attempt with the explicit UTC
    completion timestamp and Python-computed score. Any failure rolls back.
    """
    if not isinstance(owner_id, UUID) or not isinstance(question_id, UUID):
        raise TypeError("owner_id and question_id must be UUIDs from the trusted context")
    if not isinstance(document_id, UUID):
        raise TypeError("document_id must be a UUID from the trusted context")
    if graded.score is not None and not 0.0 <= graded.score <= 100.0:
        raise ValueError("score must be within [0, 100]")
    cited = [item.chunk_id for grade in graded.grades for item in grade.evidence]
    quotes = [item.quote for grade in graded.grades for item in grade.evidence]
    attempt_id = uuid4()
    completed_at = ensure_utc(now or utc_now())
    with conn.transaction():
        # Lock in strict documents -> topics -> questions -> reviews order to match triggers.
        _lock_document(conn, document_id=document_id, owner_id=owner_id)
        question_meta = conn.execute(
            "select topic_id, document_id, review_cycle_id from public.questions"
            " where id = %s and owner_id = %s",
            (question_id, owner_id),
        ).fetchone()
        if question_meta is None or question_meta[1] != document_id:
            raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
        topic = conn.execute(
            "select id from public.topics"
            " where id = %s and document_id = %s and owner_id = %s for update",
            (question_meta[0], document_id, owner_id),
        ).fetchone()
        if topic is None:
            raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
        question = conn.execute(
            "select id, document_id, review_cycle_id from public.questions"
            " where id = %s and document_id = %s and owner_id = %s for update",
            (question_id, document_id, owner_id),
        ).fetchone()
        if question is None:
            raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
        review_cycle_id = question[2]
        if review_cycle_id is not None:
            rev = conn.execute(
                """select cycle_id, due_at
                     from public.reviews
                    where owner_id = %s and document_id = %s and topic_id = %s
                    for update""",
                (owner_id, document_id, question_meta[0]),
            ).fetchone()
            if (
                rev is None
                or rev[0] != review_cycle_id
                or not is_review_due(ensure_utc(rev[1]), now=completed_at)
            ):
                raise ReviewError("review_stale", _REVIEW_STALE_MESSAGE)
        rows = conn.execute(
            "select id, content from public.chunks"
            " where id = any(%s) and document_id = %s and owner_id = %s",
            (cited, document_id, owner_id),
        ).fetchall()
        contents = {row[0]: row[1] for row in rows}
        if set(contents) != set(cited):
            raise GradingError("grading_stale", _STALE_MESSAGE)
        for chunk_id, quote in zip(cited, quotes, strict=True):
            if quote not in contents[chunk_id]:
                raise GradingError("grading_stale", _STALE_MESSAGE)
        try:
            conn.execute(
                """insert into public.attempts
                     (id, document_id, owner_id, question_id, answer, score, feedback, created_at)
                   values (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    attempt_id, document_id, owner_id, question_id, answer,
                    graded.score, json.dumps(build_feedback_payload(graded)), completed_at,
                ),
            )
        except pg_errors.RaiseException as exc:
            if "review_stale" in str(exc):
                raise ReviewError("review_stale", _REVIEW_STALE_MESSAGE) from None
            raise
    conn.commit()
    return attempt_id


def project_attempt(
    *,
    attempt_id: UUID,
    question_id: UUID,
    score: float | None,
    feedback: dict,
) -> Attempt:
    """Project stored values onto the public Attempt DTO (rubric excluded)."""
    if not isinstance(feedback, dict) or feedback.get("version") != "v1":
        raise ValueError("unknown feedback payload")
    summary = feedback.get("summary")
    items = feedback.get("evidence")
    if not isinstance(summary, str) or not isinstance(items, list):
        raise TypeError("unknown feedback payload")
    evidence = [
        Evidence(
            chunk_id=UUID(item["chunk_id"]),
            quote=item["quote"],
            page_number=item.get("page_number"),
            paragraph_number=item.get("paragraph_number"),
        )
        for item in items
    ]
    return Attempt(id=attempt_id, question_id=question_id, score=score,
                   feedback=summary, evidence=evidence)


def grade_attempt(
    conn: Connection,
    *,
    owner_id: UUID,
    question_id: UUID,
    answer: str,
    now: datetime | None = None,
    client,
) -> Attempt:
    """Grade one answer through the trusted seam and persist the attempt.

    Loads the saved rubric with revalidated evidence, checks any attached
    review cycle, grades with at most one retry, and stores the validated
    attempt at ``now``. Stale evidence, stale reviews, and provider failures
    persist nothing; ungradable answers persist with a null score.
    """
    bundle = load_gradable(conn, owner_id=owner_id, question_id=question_id, now=now)
    graded = grade_answer(
        bundle.prompt, bundle.criteria, bundle.contexts, answer,
        language=bundle.language, client=client,
    )
    attempt_id = store_attempt(
        conn, owner_id=owner_id, question_id=bundle.question_id,
        document_id=bundle.document_id, answer=answer, graded=graded, now=now,
    )
    return project_attempt(
        attempt_id=attempt_id, question_id=bundle.question_id,
        score=graded.score, feedback=build_feedback_payload(graded),
    )


def answer_document_question(
    conn: Connection,
    encoder: PassageEncoder,
    *,
    owner_id: UUID,
    document_id: UUID,
    question: str,
    language: str,
    client,
) -> AskResult:
    """Answer one question from the active document only (no persistence).

    Confirms ownership, retrieves a bounded same-document evidence set, and
    answers with citations or refuses. Foreign and inactive-document evidence
    never reaches the model.
    """
    if not isinstance(owner_id, UUID) or not isinstance(document_id, UUID):
        raise TypeError("owner_id and document_id must be UUIDs from the trusted context")
    if language not in ("en", "hi"):
        raise ValueError("unknown language")
    document = conn.execute(
        "select id from public.documents where id = %s and owner_id = %s",
        (document_id, owner_id),
    ).fetchone()
    if document is None:
        raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
    hits = hybrid_search(
        conn, encoder, owner_id=owner_id, document_id=document_id, query=question, top_n=8
    )
    contexts: list[QuestionContext] = []
    total_chars = 0
    for hit in hits:
        if total_chars + len(hit.content) > QA_MAX_CONTEXT_CHARS and contexts:
            break
        contexts.append(
            QuestionContext(
                chunk_id=hit.chunk_id, page_number=hit.page_number,
                paragraph_number=hit.paragraph_number, content=hit.content,
            )
        )
        total_chars += len(hit.content)
    answered = answer_question(contexts, question, language=language, client=client)
    evidence: list[Evidence] = []
    seen: set[tuple[str, str]] = set()
    for claim in answered.claims:
        for item in claim.evidence:
            key = (str(item.chunk_id), item.quote)
            if key in seen:
                continue
            seen.add(key)
            evidence.append(
                Evidence(
                    chunk_id=item.chunk_id, quote=item.quote,
                    page_number=item.page_number, paragraph_number=item.paragraph_number,
                )
            )
    return AskResult(status=answered.status, answer=answered.answer, evidence=evidence)  # type: ignore[arg-type]


@dataclass(frozen=True)
class ReviewRow:
    """One persisted OCR review page with trusted ownership."""

    page_number: int
    status: str
    draft_text: str
    uncertain_spans: tuple[tuple[int, int], ...]
    confirmed_text: str | None


def _parse_spans(raw: object) -> tuple[tuple[int, int], ...]:
    if not isinstance(raw, list):
        return ()
    spans: list[tuple[int, int]] = []
    for entry in raw:
        if (
            isinstance(entry, dict)
            and isinstance(entry.get("start"), int)
            and isinstance(entry.get("end"), int)
            and 0 <= entry["start"] < entry["end"]
        ):
            spans.append((entry["start"], entry["end"]))
    return tuple(spans)


def _row_to_review(row) -> ReviewRow:
    return ReviewRow(
        page_number=row[0],
        status=row[1],
        draft_text=row[2] or "",
        uncertain_spans=_parse_spans(row[3]),
        confirmed_text=row[4],
    )


def list_review_pages(
    conn: Connection, *, document_id: UUID, owner_id: UUID
) -> list[ReviewRow]:
    """List persisted review pages in physical page order."""
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    rows = conn.execute(
        """select page_number, status, draft_text, uncertain_spans, confirmed_text
             from public.ocr_pages
            where document_id = %s and owner_id = %s
            order by page_number asc""",
        (document_id, owner_id),
    ).fetchall()
    return [_row_to_review(row) for row in rows]


def save_review_draft(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    page_number: int,
    draft_text: str,
    uncertain_spans: list[tuple[int, int]],
    status: OcrStatus = "needs_review",
) -> ReviewRow:
    """Insert or refresh one review draft without touching learner decisions.

    Existing ``confirmed`` and ``skipped`` rows keep their state, so resumed
    preparation never overwrites a decision. Commits on success.
    """
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    if page_number < 1:
        raise ValueError("page_number must be one-based")
    if status not in ("needs_review", "failed"):
        raise ValueError("drafts start as needs_review or failed")
    spans = [{"start": start, "end": end} for start, end in uncertain_spans]
    with conn.transaction():
        _lock_document(conn, document_id=document_id, owner_id=owner_id)
        row = conn.execute(
            """insert into public.ocr_pages
                 (document_id, owner_id, page_number, status, draft_text,
                  uncertain_spans, confirmed_text, updated_at)
               values (%s, %s, %s, %s, %s, %s, null, now())
               on conflict (document_id, page_number) do update set
                 status = case
                   when public.ocr_pages.status in ('confirmed', 'skipped')
                   then public.ocr_pages.status else excluded.status end,
                 draft_text = case
                   when public.ocr_pages.status in ('confirmed', 'skipped')
                   then public.ocr_pages.draft_text else excluded.draft_text end,
                 uncertain_spans = case
                   when public.ocr_pages.status in ('confirmed', 'skipped')
                   then public.ocr_pages.uncertain_spans else excluded.uncertain_spans end,
                 confirmed_text = case
                   when public.ocr_pages.status in ('confirmed', 'skipped')
                   then public.ocr_pages.confirmed_text else null end,
                 updated_at = now()
               returning page_number, status, draft_text, uncertain_spans, confirmed_text""",
            (document_id, owner_id, page_number, status, draft_text, json.dumps(spans)),
        ).fetchone()
        assert row is not None
    conn.commit()
    return _row_to_review(row)


def decide_review_page(
    conn: Connection,
    *,
    document_id: UUID,
    owner_id: UUID,
    page_number: int,
    decision: str,
    text: str | None,
) -> ReviewRow:
    """Apply a learner confirm/skip decision to one review page.

    Confirms validate non-blank canonical text; skips record an explicit
    no-content decision. Ready documents reject changes so indexed chunks
    never drift from confirmed text. Commits on success.
    """
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    confirmed = validate_confirmation(text, decision=decision)
    with conn.transaction():
        _lock_document(conn, document_id=document_id, owner_id=owner_id)
        document = conn.execute(
            "select status from public.documents where id = %s and owner_id = %s",
            (document_id, owner_id),
        ).fetchone()
        if document is None:
            raise RetrievalError("indexing_aborted", _MISSING_MESSAGE)
        if document[0] == "ready":
            raise OcrError(
                "review_conflict",
                "This source is already prepared. Delete it and re-import to change the text.",
            )
        row = conn.execute(
            """select page_number, status, draft_text, uncertain_spans, confirmed_text
                 from public.ocr_pages
                where document_id = %s and owner_id = %s and page_number = %s
                for update""",
            (document_id, owner_id, page_number),
        ).fetchone()
        if row is None:
            raise OcrError("review_invalid", "This review page no longer exists.")
        current = _row_to_review(row)
        if decision == "confirm":
            assert confirmed is not None
            if current.status == "confirmed" and current.confirmed_text == confirmed:
                result = current
            else:
                updated = conn.execute(
                    """update public.ocr_pages
                          set status = 'confirmed', confirmed_text = %s, updated_at = now()
                        where document_id = %s and owner_id = %s and page_number = %s
                    returning page_number, status, draft_text, uncertain_spans, confirmed_text""",
                    (confirmed, document_id, owner_id, page_number),
                ).fetchone()
                assert updated is not None
                result = _row_to_review(updated)
        else:
            if current.status == "skipped":
                result = current
            else:
                updated = conn.execute(
                    """update public.ocr_pages
                          set status = 'skipped', confirmed_text = null, updated_at = now()
                        where document_id = %s and owner_id = %s and page_number = %s
                    returning page_number, status, draft_text, uncertain_spans, confirmed_text""",
                    (document_id, owner_id, page_number),
                ).fetchone()
                assert updated is not None
                result = _row_to_review(updated)
    conn.commit()
    return result


def unresolved_review_pages(
    conn: Connection, *, document_id: UUID, owner_id: UUID
) -> list[int]:
    """Return physical page numbers still awaiting a learner decision."""
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    rows = conn.execute(
        """select page_number from public.ocr_pages
            where document_id = %s and owner_id = %s
              and status in ('needs_review', 'failed')
            order by page_number asc""",
        (document_id, owner_id),
    ).fetchall()
    return [row[0] for row in rows]


def confirmed_review_units(
    conn: Connection, *, document_id: UUID, owner_id: UUID
) -> list[tuple[int, str]]:
    """Return ``(page_number, confirmed_text)`` pairs in page order."""
    if not isinstance(document_id, UUID) or not isinstance(owner_id, UUID):
        raise TypeError("document_id and owner_id must be UUIDs from the trusted context")
    rows = conn.execute(
        """select page_number, confirmed_text from public.ocr_pages
            where document_id = %s and owner_id = %s and status = 'confirmed'
            order by page_number asc""",
        (document_id, owner_id),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def project_review_page(row: ReviewRow) -> ReviewPage:
    """Project one stored review row onto the public DTO."""
    return ReviewPage(
        page_number=row.page_number,
        status=row.status,  # type: ignore[arg-type]
        draft_text=row.draft_text,
        uncertain_spans=[
            ReviewSpan(start=start, end=end) for start, end in row.uncertain_spans
        ],
        confirmed_text=row.confirmed_text,
    )
