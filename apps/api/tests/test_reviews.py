"""Clock-controlled unit, seam, and route contract tests for spaced repetition."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import httpx
import pytest

from app.config import Settings
from app.grading import CriterionGrade, GradedAnswer, GradeEvidence
from app.indexing import create_question, load_gradable, store_attempt
from app.main import create_app
from app.reviews import (
    ReviewError,
    ReviewSchedule,
    advance_review_schedule,
    ensure_utc,
    interval_for_stage,
    is_review_due,
    schedule_initial_review,
)
from app.supabase import Learner, Session, get_learner

OWNER = UUID("00000000-0000-4000-8000-000000000001")
DOC = UUID("11111111-1111-4111-8111-111111111111")
TOPIC_A = UUID("22222222-2222-4222-8222-222222222222")
CHUNK_A = UUID("33333333-3333-4333-8333-333333333333")
QUESTION_A = UUID("44444444-4444-4444-8444-444444444444")
CYCLE_1 = UUID("55555555-5555-4555-8555-555555555555")
CYCLE_2 = UUID("66666666-6666-4666-8666-666666666666")
QUOTE = "Light-dependent reactions split water and release oxygen."


class FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = ensure_utc(current)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **delta) -> datetime:
        self.current = self.current + timedelta(**delta)
        return self.current


class ScriptedSpark:
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.question_calls = 0

    def complete_question(self, *, system: str, user: str) -> str:
        self.question_calls += 1
        return self.reply_text

    def complete_verdict(self, *, system: str, user: str) -> str:
        return json.dumps(
            {
                "question_supported": True,
                "question_issue": "",
                "criteria": [
                    {"id": "c1", "supported": True, "issue": ""},
                    {"id": "c2", "supported": True, "issue": ""},
                ],
            }
        )


class _FakeResult:
    def __init__(self, rows) -> None:
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _ReviewConn:
    def __init__(
        self,
        *,
        review_row: tuple[UUID, datetime] | None,
        question_review_cycle_id: UUID | None = CYCLE_1,
    ) -> None:
        self.review_row = review_row
        self.question_review_cycle_id = question_review_cycle_id
        self.question_calls = 0
        self.inserts: list[tuple[str, tuple]] = []
        self.committed = False

    def transaction(self):
        return nullcontext()

    def commit(self):
        self.committed = True

    def execute(self, sql: str, params=()):
        normalized = " ".join(sql.split()).lower()
        if "from public.topics" in normalized and "select title" in normalized:
            return _FakeResult([("Light reactions",)])
        if "from public.topic_evidence" in normalized:
            return _FakeResult([(CHUNK_A, 1, None, QUOTE)])
        if "from public.mastery" in normalized:
            return _FakeResult([("medium",)])
        if "from public.reviews" in normalized:
            return _FakeResult([self.review_row] if self.review_row is not None else [])
        if "from public.questions" in normalized and "select prompt" in normalized:
            return _FakeResult([])
        if "from public.questions" in normalized and "review_cycle_id" in normalized:
            if "for update" in normalized:
                return _FakeResult([(QUESTION_A, DOC, self.question_review_cycle_id)])
            if "select topic_id, document_id, review_cycle_id" in normalized:
                return _FakeResult([(TOPIC_A, DOC, self.question_review_cycle_id)])
            return _FakeResult(
                [(QUESTION_A, DOC, TOPIC_A, "causal", "en", "Why does oxygen form?", self.question_review_cycle_id)]
            )
        if "from private.question_rubrics" in normalized:
            return _FakeResult(
                [
                    (
                        {
                            "version": "v1",
                            "criteria": [
                                {
                                    "id": "c1",
                                    "concept": "Water splitting releases oxygen",
                                    "weight": 50,
                                    "evidence": [{"chunk_id": str(CHUNK_A), "quote": QUOTE}],
                                },
                                {
                                    "id": "c2",
                                    "concept": "Light drives electron flow",
                                    "weight": 50,
                                    "evidence": [{"chunk_id": str(CHUNK_A), "quote": QUOTE}],
                                },
                            ],
                        },
                    )
                ]
            )
        if "from public.chunks" in normalized and "ts_rank_cd" in normalized:
            return _FakeResult([])
        if "from public.chunks" in normalized and "page_number" in normalized:
            return _FakeResult([(CHUNK_A, 1, None, QUOTE)])
        if "from public.chunks" in normalized and "content" in normalized:
            return _FakeResult([(CHUNK_A, QUOTE)])
        if "from public.documents" in normalized and "for update" in normalized:
            return _FakeResult([(DOC,)])
        if "from public.topics" in normalized and "for update" in normalized:
            return _FakeResult([(TOPIC_A,)])
        if "from public.chunks" in normalized:
            return _FakeResult([(CHUNK_A,)])
        if normalized.startswith(("insert into public.questions", "insert into private.question_rubrics", "insert into public.attempts")):
            self.inserts.append((normalized, params))
            return _FakeResult([])
        raise AssertionError(f"Unexpected SQL: {sql}")


def test_pure_schedule_cadence_boundaries_and_resets():
    t0 = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    assert ensure_utc(datetime(2026, 12, 12, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))) == t0
    with pytest.raises(ValueError):
        ensure_utc(datetime(2026, 12, 12, 10, 0))

    assert interval_for_stage(1) == 1
    assert interval_for_stage(2) == 3
    assert interval_for_stage(3) == 7
    with pytest.raises(ValueError):
        interval_for_stage(4)

    initial = schedule_initial_review(t0, cycle_id=CYCLE_1)
    assert initial == ReviewSchedule(
        stage=1, due_at=t0 + timedelta(days=1), cycle_id=CYCLE_1,
    )
    assert initial.interval_days == 1
    assert is_review_due(initial.due_at, initial.due_at - timedelta(microseconds=1)) is False
    assert is_review_due(initial.due_at, initial.due_at) is True
    assert is_review_due(initial.due_at, initial.due_at + timedelta(seconds=1)) is True

    # Null score preserves exact stage, due_at, and cycle_id so review remains retryable.
    ungradable = advance_review_schedule(initial, score=None, now=initial.due_at)
    assert ungradable == initial

    # Stage 1 -> Stage 2 (+3d) at exact 60 boundary.
    step2 = advance_review_schedule(initial, score=60.0, now=t0 + timedelta(days=1))
    assert step2.stage == 2 and step2.interval_days == 3
    assert step2.due_at == t0 + timedelta(days=4)
    assert step2.cycle_id != initial.cycle_id

    # Stage 2 -> Stage 3 (+7d).
    step3 = advance_review_schedule(step2, score=85.0, now=step2.due_at)
    assert step3.stage == 3 and step3.interval_days == 7
    assert step3.due_at == t0 + timedelta(days=11)

    # Stage 3 -> Stage 3 (+7d ongoing cadence).
    step4 = advance_review_schedule(step3, score=100.0, now=step3.due_at)
    assert step4.stage == 3 and step4.interval_days == 7
    assert step4.due_at == t0 + timedelta(days=18)

    # Boundary failures (< 60: 59, 59.99, 0) reset back to stage 1 (+1d) from any stage.
    for failure_score in (59.0, 59.99, 0.0):
        reset = advance_review_schedule(step4, score=failure_score, now=step4.due_at)
        assert reset.stage == 1 and reset.interval_days == 1
        assert reset.due_at == step4.due_at + timedelta(days=1)
        assert reset.cycle_id != step4.cycle_id


def test_create_question_review_mode_requires_due_cycle_and_keeps_practice_separate():
    due_at = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    clock = FakeClock(due_at - timedelta(seconds=1))
    reply = json.dumps(
        {
            "rubric_version": "v1",
            "prompt": "Why does light splitting of water produce oxygen?",
            "criteria": [
                {
                    "id": "c1",
                    "concept": "Water splitting",
                    "weight": 50,
                    "evidence": [{"chunk_id": str(CHUNK_A), "quote": QUOTE}],
                },
                {
                    "id": "c2",
                    "concept": "Oxygen release",
                    "weight": 50,
                    "evidence": [{"chunk_id": str(CHUNK_A), "quote": QUOTE}],
                },
            ],
        }
    )

    # Not due before T+1d: raises review_not_due before calling Spark or writing SQL rows.
    spark_before = ScriptedSpark(reply)
    conn_before = _ReviewConn(review_row=(CYCLE_1, due_at))
    with pytest.raises(ReviewError) as error:
        create_question(
            conn_before, document_id=DOC, owner_id=OWNER, topic_id=TOPIC_A,
            kind="causal", language="en", mode="review", now=clock(), client=spark_before,
        )
    assert error.value.code == "review_not_due"
    assert spark_before.question_calls == 0
    assert conn_before.inserts == []

    # Ordinary practice on the same non-due/due topic succeeds and leaves review_cycle_id NULL.
    spark_practice = ScriptedSpark(reply)
    conn_practice = _ReviewConn(review_row=(CYCLE_1, due_at))
    practice_dto = create_question(
        conn_practice, document_id=DOC, owner_id=OWNER, topic_id=TOPIC_A,
        kind="causal", language="en", mode="practice", now=due_at, client=spark_practice,
    )
    assert practice_dto.mode == "practice"
    assert conn_practice.inserts[0][1][-1] is None

    # Exact due instant attaches CYCLE_1 and projects mode="review".
    spark_due = ScriptedSpark(reply)
    conn_due = _ReviewConn(review_row=(CYCLE_1, due_at))
    review_dto = create_question(
        conn_due, document_id=DOC, owner_id=OWNER, topic_id=TOPIC_A,
        kind="causal", language="en", mode="review", now=due_at, client=spark_due,
    )
    assert review_dto.mode == "review"
    assert conn_due.inserts[0][1][-1] == CYCLE_1


def test_stale_review_question_rejected_before_grading_and_attempt_insert():
    due_at = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    graded_80 = GradedAnswer(
        gradable=True,
        score=80.0,
        feedback="Accurate explanation.",
        grades=(
            CriterionGrade(
                id="c1",
                status="met",
                evidence=(GradeEvidence(chunk_id=CHUNK_A, quote=QUOTE, page_number=1, paragraph_number=None),),
            ),
        ),
    )

    # Earlier cycle_1 question cannot consume cycle_2.
    stale_conn = _ReviewConn(review_row=(CYCLE_2, due_at), question_review_cycle_id=CYCLE_1)
    with pytest.raises(ReviewError) as load_err:
        load_gradable(stale_conn, owner_id=OWNER, question_id=QUESTION_A, now=due_at)
    assert load_err.value.code == "review_stale"

    with pytest.raises(ReviewError) as store_err:
        store_attempt(
            stale_conn, owner_id=OWNER, question_id=QUESTION_A, document_id=DOC,
            answer="Because water splits.", graded=graded_80, now=due_at,
        )
    assert store_err.value.code == "review_stale"
    assert stale_conn.inserts == []

    # Future due_at on matching cycle also rejects as stale at write time.
    future_conn = _ReviewConn(review_row=(CYCLE_1, due_at + timedelta(days=3)), question_review_cycle_id=CYCLE_1)
    with pytest.raises(ReviewError) as future_err:
        store_attempt(
            future_conn, owner_id=OWNER, question_id=QUESTION_A, document_id=DOC,
            answer="Replay attempt.", graded=graded_80, now=due_at,
        )
    assert future_err.value.code == "review_stale"
    assert future_conn.inserts == []

    # Ungradable (score=None) on due review writes attempt at explicit clock UTC timestamp.
    valid_conn = _ReviewConn(review_row=(CYCLE_1, due_at), question_review_cycle_id=CYCLE_1)
    ungraded = GradedAnswer(
        gradable=False,
        score=None,
        feedback="Could not tell.",
        grades=(
            CriterionGrade(
                id="c1",
                status="missing",
                evidence=(GradeEvidence(chunk_id=CHUNK_A, quote=QUOTE, page_number=1, paragraph_number=None),),
            ),
        ),
    )
    store_attempt(
        valid_conn, owner_id=OWNER, question_id=QUESTION_A, document_id=DOC,
        answer="Unsure", graded=ungraded, now=due_at,
    )
    assert valid_conn.committed is True
    assert valid_conn.inserts[0][1][-1] == due_at
    assert valid_conn.inserts[0][1][5] is None


def test_reviews_route_filters_orders_and_maps_due_errors(monkeypatch):
    clock = FakeClock(datetime(2026, 12, 13, 10, 0, tzinfo=UTC))
    captured: list[tuple[str, dict]] = []

    async def fake_select_owned(_learner, table, columns, **params):
        captured.append((table, {"columns": columns, **params}))
        return [
            {
                "topic_id": str(TOPIC_A),
                "document_id": str(DOC),
                "due_at": "2026-12-13T10:00:00+00:00",
                "stage": 2,
                "topics": {
                    "title": "Light reactions",
                    "documents": {"title": "Photosynthesis notes"},
                    "mastery": {"difficulty": "hard"},
                },
            }
        ]

    monkeypatch.setattr("app.routes.select_owned", fake_select_owned)

    async def run():
        app = create_app(Settings(cors_origins=("https://tutor.example",)), clock=clock)

        async def fake_learner():
            async with httpx.AsyncClient() as client:
                yield Learner(Session(id=OWNER, is_anonymous=True), client)

        app.dependency_overrides[get_learner] = fake_learner
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            due = await client.get("/reviews?due_only=true&limit=10&offset=5")
            assert due.status_code == 200
            rows = due.json()
            assert rows == [
                {
                    "topic_id": str(TOPIC_A),
                    "document_id": str(DOC),
                    "topic_title": "Light reactions",
                    "document_title": "Photosynthesis notes",
                    "difficulty": "hard",
                    "stage": 2,
                    "interval_days": 3,
                    "due_at": "2026-12-13T10:00:00Z",
                    "is_due": True,
                }
            ]
            assert captured[0][0] == "reviews"
            assert captured[0][1]["order"] == "due_at.asc,topic_id.asc"
            assert captured[0][1]["due_at"] == "lte.2026-12-13T10:00:00+00:00"
            assert captured[0][1]["limit"] == "10"
            assert captured[0][1]["offset"] == "5"

            # Advance due_at by 1 second relative to clock -> not due when due_only=false.
            clock.advance(seconds=-1)
            not_due = await client.get("/reviews")
            assert not_due.status_code == 200
            assert not_due.json()[0]["is_due"] is False

    asyncio.run(run())


def test_review_route_maps_conflict_errors(monkeypatch):
    clock = FakeClock(datetime(2026, 12, 13, 10, 0, tzinfo=UTC))

    async def fake_select_owned(_learner, table, _columns, **_params):
        if table == "topics":
            return [{"id": str(TOPIC_A)}]
        if table == "questions":
            return [{"id": str(QUESTION_A)}]
        raise AssertionError(table)

    class _Doc:
        id = DOC
        status = "ready"

    async def fake_find_document(_learner, _document_id):
        return _Doc()

    def fake_create_question(*_args, **_kwargs):
        raise ReviewError("review_not_due", "This topic does not have a due scheduled review right now.")

    def fake_grade_attempt(*_args, **_kwargs):
        raise ReviewError("review_stale", "This scheduled review has already changed or been completed.")

    monkeypatch.setenv("DATABASE_URL", "postgres://test:test@localhost:5432/test")
    monkeypatch.setenv("META_API_KEY", "test-key")
    monkeypatch.setattr("app.tutor.psycopg.connect", lambda *_args, **_kwargs: nullcontext(object()))
    monkeypatch.setattr("app.routes.select_owned", fake_select_owned)
    monkeypatch.setattr("app.routes.find_document", fake_find_document)
    monkeypatch.setattr("app.tutor.create_question", fake_create_question)
    monkeypatch.setattr("app.tutor.grade_attempt", fake_grade_attempt)

    async def run():
        app = create_app(Settings(cors_origins=("https://tutor.example",)), clock=clock)

        async def fake_learner():
            async with httpx.AsyncClient() as client:
                yield Learner(Session(id=OWNER, is_anonymous=True), client)

        app.dependency_overrides[get_learner] = fake_learner
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            not_due = await client.post(
                "/questions",
                json={
                    "document_id": str(DOC),
                    "topic_id": str(TOPIC_A),
                    "kind": "causal",
                    "language": "en",
                    "mode": "review",
                },
            )
            assert not_due.status_code == 409
            assert not_due.json()["detail"]["code"] == "review_not_due"

            stale = await client.post(
                "/attempts",
                json={"question_id": str(QUESTION_A), "answer": "My answer"},
            )
            assert stale.status_code == 409
            assert stale.json()["detail"]["code"] == "review_stale"

    asyncio.run(run())
