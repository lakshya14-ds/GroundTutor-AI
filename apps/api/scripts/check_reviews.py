"""Spaced repetition gates: hosted scheduling, backfill, concurrency, and isolation.

Needs DATABASE_URL plus Supabase URL/publishable key in .env / environment:
- Verifies no reviews row exists before a topic becomes weak (< 60 twice).
- Verifies exact 0/59/60/null score boundaries through PostgreSQL triggers.
- Verifies clock-controlled 1 -> 3 -> 7 -> 7 day progression and < 60 reset to 1 day.
- Verifies ordinary practice and question generation never consume a scheduled review.
- Verifies ungradable (null) answers keep the review due and retryable.
- Verifies replay/stale review rejection and concurrent attempt mutual exclusion.
- Verifies historical weak-topic backfill idempotency.
- Verifies two-user and two-document isolation, queue ordering/pagination, and
  cascading cleanup on source deletion.

Run from the repo root::

    uv run --directory apps/api python -m scripts.check_reviews
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
from dotenv import dotenv_values, load_dotenv

from app.config import Settings
from app.grading import CriterionGrade, GradedAnswer, GradeEvidence, GradingError
from app.indexing import (
    create_question,
    grade_attempt,
    index_document_chunks,
    set_document_status,
    store_attempt,
    store_topics,
)
from app.ingestion.notes import extract_notes
from app.main import create_app
from app.retrieval.chunking import build_windows
from app.retrieval.embeddings import TestEncoder
from app.retrieval.errors import RetrievalError
from app.retrieval.testing import WhitespaceTokenizer
from app.reviews import ReviewError, ensure_utc
from app.topics import GroundedTopic

MATERIAL = (
    (
        "Photosynthesis converts light into chemical energy in chloroplasts. "
        "Light-dependent reactions run in the thylakoid membranes and split water, "
        "releasing oxygen while producing ATP and NADPH."
    ),
    (
        "The Calvin cycle fixes carbon dioxide into sugar in the stroma. It consumes "
        "ATP and NADPH produced by the light-dependent reactions, so sugar synthesis "
        "stalls when light reactions stop."
    ),
)
QUOTE_1 = "Light-dependent reactions run in the thylakoid membranes"
QUOTE_2 = "split water, releasing oxygen"


class FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = ensure_utc(current)

    def __call__(self) -> datetime:
        return self.current

    def set(self, target: datetime) -> datetime:
        self.current = ensure_utc(target)
        return self.current


class ScriptedClient:
    def __init__(self, first, second=()):
        self.first = list(first)
        self.second = list(second)
        self.first_calls = 0
        self.second_calls = 0

    def _next(self, items, count):
        item = items[min(count - 1, len(items) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    def complete_question(self, *, system, user):
        self.first_calls += 1
        return self._next(self.first, self.first_calls)

    def complete_verdict(self, *, system, user):
        self.second_calls += 1
        return self._next(self.second, self.second_calls)

    def complete_grade(self, *, system, user):
        self.first_calls += 1
        return self._next(self.first, self.first_calls)

    def complete_grade_verdict(self, *, system, user):
        self.second_calls += 1
        return self._next(self.second, self.second_calls)


def q_reply(prompt: str, chunks: list[UUID]) -> str:
    return json.dumps(
        {
            "rubric_version": "v1",
            "prompt": prompt,
            "criteria": [
                {
                    "id": "c1",
                    "concept": "Light reactions run in thylakoid membranes",
                    "weight": 50,
                    "evidence": [{"chunk_id": str(chunks[0]), "quote": QUOTE_1}],
                },
                {
                    "id": "c2",
                    "concept": "Water splitting releases oxygen",
                    "weight": 50,
                    "evidence": [{"chunk_id": str(chunks[0]), "quote": QUOTE_2}],
                },
            ],
        }
    )


def q_verdict() -> str:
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


def g_reply(statuses: tuple[str, str], chunks: list[UUID], *, gradable: bool = True) -> str:
    quotes = ((chunks[0], QUOTE_1), (chunks[0], QUOTE_2))
    return json.dumps(
        {
            "gradable": gradable,
            "results": [
                {
                    "id": cid,
                    "status": status,
                    "evidence": [{"chunk_id": str(chunk), "quote": quote}],
                }
                for cid, status, (chunk, quote) in zip(("c1", "c2"), statuses, quotes, strict=True)
            ],
            "feedback": "Grounded explanation checked against source.",
        }
    )


def g_verdict() -> str:
    return json.dumps(
        {
            "gradable_supported": True,
            "results": [
                {"id": "c1", "supported": True, "issue": ""},
                {"id": "c2", "supported": True, "issue": ""},
            ],
            "feedback_supported": True,
            "feedback_issue": "",
        }
    )


def make_grade(score: float | None, chunk: UUID, *, feedback: str = "Graded") -> GradedAnswer:
    status = "met" if (score or 0) >= 60 else "missing"
    return GradedAnswer(
        gradable=score is not None,
        score=score,
        feedback=feedback,
        grades=(
            CriterionGrade(
                id="c1",
                status=status,
                evidence=(GradeEvidence(chunk_id=chunk, quote=QUOTE_1, page_number=None, paragraph_number=1),),
            ),
        ),
    )


async def create_user(project: httpx.AsyncClient) -> tuple[UUID, dict[str, str]]:
    response = await project.post("/auth/v1/signup", json={})
    response.raise_for_status()
    payload = response.json()
    return UUID(payload["user"]["id"]), {"Authorization": f"Bearer {payload['access_token']}"}


def setup_ready_document(db: psycopg.Connection, owner: UUID, title: str) -> tuple[UUID, list[UUID], UUID]:
    doc = uuid4()
    corpus = "\n\n".join(MATERIAL)
    with db.transaction():
        db.execute(
            "insert into public.documents (id, owner_id, title, kind, source_text)"
            " values (%s, %s, %s, 'text', %s)",
            (doc, owner, title, corpus),
        )
    set_document_status(db, document_id=doc, owner_id=owner, status="processing", expected_from="pending")
    units = list(extract_notes(corpus).chunks)
    windows = build_windows(units, WhitespaceTokenizer())
    encoder = TestEncoder()
    chunks = index_document_chunks(
        db, document_id=doc, owner_id=owner, windows=windows,
        embeddings=encoder.embed_passages([w.content for w in windows]),
    )
    (topic,) = store_topics(
        db, document_id=doc, owner_id=owner,
        topics=[
            GroundedTopic(
                title="Plant energy",
                evidence=((chunks[0], MATERIAL[0]), (chunks[1], MATERIAL[1])),
            )
        ],
    )
    set_document_status(db, document_id=doc, owner_id=owner, status="ready", expected_from="processing")
    return doc, chunks, topic


def review_state(db: psycopg.Connection, topic: UUID) -> tuple[int, datetime, UUID] | None:
    row = db.execute(
        "select stage, due_at, cycle_id from public.reviews where topic_id = %s",
        (topic,),
    ).fetchone()
    if row is None:
        return None
    return (row[0], ensure_utc(row[1]), row[2])


async def run() -> None:
    repo = Path(__file__).resolve().parents[3]
    load_dotenv(repo / ".env")
    values = dotenv_values(repo / ".env")
    dsn = os.getenv("DATABASE_URL") or values.get("DATABASE_URL")
    supabase_url = os.getenv("SUPABASE_URL") or values.get("SUPABASE_URL")
    publishable_key = os.getenv("SUPABASE_PUBLISHABLE_KEY") or values.get("SUPABASE_PUBLISHABLE_KEY")
    if not dsn or not supabase_url or not publishable_key:
        print("check_reviews skipped: DATABASE_URL or Supabase settings are absent.")
        return

    with psycopg.connect(dsn, sslmode="require", autocommit=True) as db:
        db.execute("notify pgrst, 'reload schema'")

    t0 = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    clock = FakeClock(t0)
    app = create_app(
        Settings(
            supabase_url=supabase_url,
            supabase_publishable_key=publishable_key,
            cors_origins=("https://tutor.example",),
        ),
        clock=clock,
    )

    owner_a: UUID | None = None
    owner_b: UUID | None = None
    docs_to_clean: list[UUID] = []

    try:
        async with httpx.AsyncClient(
            base_url=supabase_url,
            headers={"apikey": publishable_key},
            timeout=15.0,
        ) as project:
            owner_a, auth_a = await create_user(project)
            owner_b, auth_b = await create_user(project)

        with psycopg.connect(dsn, sslmode="require", autocommit=True) as db:
            doc_a1, chunks_a1, topic_a1 = setup_ready_document(db, owner_a, "Source A1")
            doc_a2, chunks_a2, topic_a2 = setup_ready_document(db, owner_a, "Source A2")
            doc_b, chunks_b, topic_b = setup_ready_document(db, owner_b, "Source B")
            docs_to_clean.extend([doc_a1, doc_a2, doc_b])

            # 1. No review row before weakness; numeric 0 and null keep topic non-weak.
            assert review_state(db, topic_a1) is None
            q1 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="causal", language="en", mode="practice", now=clock(),
                client=ScriptedClient([q_reply("Why do light-dependent reactions happen in thylakoid membranes?", chunks_a1)], [q_verdict()]),
            )
            store_attempt(
                db, owner_id=owner_a, question_id=q1.id, document_id=doc_a1,
                answer="Zero attempt", graded=make_grade(0.0, chunks_a1[0]), now=clock(),
            )
            assert review_state(db, topic_a1) is None

            q2 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="paraphrase", language="en", mode="practice", now=clock(),
                client=ScriptedClient([q_reply("Summarize how water splitting yields oxygen gas.", chunks_a1)], [q_verdict()]),
            )
            grade_attempt(
                db, owner_id=owner_a, question_id=q2.id, answer="???",
                now=clock(),
                client=ScriptedClient([g_reply(("missing", "missing"), chunks_a1, gradable=False)], [g_verdict()]),
            )
            assert review_state(db, topic_a1) is None

            # Second score < 60 (boundary 59) at t1 marks topic weak -> stage=1, due_at=t1+1d.
            t1 = clock.set(t0 + timedelta(hours=1))
            q3 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="counterfactual", language="en", mode="practice", now=t1,
                client=ScriptedClient([q_reply("What stops carbon dioxide fixation in the stroma?", chunks_a1)], [q_verdict()]),
            )
            store_attempt(
                db, owner_id=owner_a, question_id=q3.id, document_id=doc_a1,
                answer="Low 59 boundary", graded=make_grade(59.0, chunks_a1[0]), now=t1,
            )
            rev1 = review_state(db, topic_a1)
            assert rev1 is not None
            stage1, due1, cycle1 = rev1
            assert stage1 == 1 and due1 == t1 + timedelta(days=1)

            # 2. Verify historical weak-topic backfill CTE is deterministic and idempotent.
            db.execute("delete from public.reviews where topic_id = %s", (topic_a1,))
            backfill_sql = """
            with second_low as (
                select q.topic_id, a.document_id, a.owner_id, a.created_at as weak_at,
                       row_number() over (partition by q.topic_id, a.document_id, a.owner_id order by a.created_at asc, a.id asc) as low_rank
                from public.attempts a
                join public.questions q on (q.id, q.document_id, q.owner_id) = (a.question_id, a.document_id, a.owner_id)
                where a.score is not null and a.score < 60
            ), weak_timestamps as (
                select m.topic_id, m.document_id, m.owner_id, coalesce(s.weak_at, m.updated_at) as weak_at
                from public.mastery m
                left join second_low s on (s.topic_id, s.document_id, s.owner_id) = (m.topic_id, m.document_id, m.owner_id) and s.low_rank = 2
                where m.is_weak and m.topic_id = %s
            )
            insert into public.reviews (topic_id, document_id, owner_id, due_at, stage, cycle_id, updated_at)
            select w.topic_id, w.document_id, w.owner_id, w.weak_at + interval '1 day', 1, gen_random_uuid(), w.weak_at
            from weak_timestamps w
            on conflict (topic_id) do nothing
            """
            first_backfill = db.execute(backfill_sql, (topic_a1,)).rowcount
            second_backfill = db.execute(backfill_sql, (topic_a1,)).rowcount
            assert first_backfill == 1 and second_backfill == 0
            backfilled = review_state(db, topic_a1)
            assert backfilled is not None and backfilled[0] == 1 and backfilled[1] == due1
            cycle1 = backfilled[2]

            # 3. Before due1 (due1 - 1s): not due, review question denied, ordinary practice leaves schedule untouched.
            t_just_before = clock.set(due1 - timedelta(seconds=1))
            try:
                create_question(
                    db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                    kind="causal", language="en", mode="review", now=t_just_before,
                    client=ScriptedClient([q_reply("Should not run?", chunks_a1)], [q_verdict()]),
                )
            except ReviewError as err:
                assert err.code == "review_not_due"
            else:
                raise AssertionError("review_not_due was not raised before due instant")

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                before_due_only = await client.get("/reviews?due_only=true", headers=auth_a)
                assert before_due_only.status_code == 200, before_due_only.text
                assert before_due_only.json() == []
                before_all = await client.get("/reviews", headers=auth_a)
                assert before_all.status_code == 200 and len(before_all.json()) == 1
                assert before_all.json()[0]["is_due"] is False

            # Ordinary practice at T2 (= due1) must NOT consume/advance/reset the review!
            t2 = clock.set(due1)
            q_ord = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="error_diagnosis", language="en", mode="practice", now=t2,
                client=ScriptedClient([q_reply("Critique a claim that ATP forms without chloroplasts.", chunks_a1)], [q_verdict()]),
            )
            assert q_ord.mode == "practice"
            store_attempt(
                db, owner_id=owner_a, question_id=q_ord.id, document_id=doc_a1,
                answer="Scored high in practice", graded=make_grade(90.0, chunks_a1[0]), now=t2,
            )
            assert review_state(db, topic_a1) == (1, due1, cycle1)

            # 4. At exact due instant t2: GET /reviews?due_only=true sees it; generating review question leaves schedule unchanged.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                at_due = await client.get("/reviews?due_only=true", headers=auth_a)
                assert at_due.status_code == 200 and len(at_due.json()) == 1
                item = at_due.json()[0]
                assert item["topic_id"] == str(topic_a1)
                assert item["document_id"] == str(doc_a1)
                assert item["stage"] == 1 and item["interval_days"] == 1 and item["is_due"] is True

            q_rev1 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="causal", language="en", mode="review", now=t2,
                client=ScriptedClient([q_reply("How does chemical energy conversion unfold in chloroplasts?", chunks_a1)], [q_verdict()]),
            )
            assert q_rev1.mode == "review"
            assert review_state(db, topic_a1) == (1, due1, cycle1)

            # Null/ungradable attempt leaves cycle1 due and retryable; failed provider grading leaves cycle1 untouched.
            store_attempt(
                db, owner_id=owner_a, question_id=q_rev1.id, document_id=doc_a1,
                answer="Unclear response", graded=make_grade(None, chunks_a1[0]), now=t2,
            )
            assert review_state(db, topic_a1) == (1, due1, cycle1)

            try:
                grade_attempt(
                    db, owner_id=owner_a, question_id=q_rev1.id, answer="Any text", now=t2,
                    client=ScriptedClient([GradingError("grading_unavailable", "down")]),
                )
            except GradingError:
                pass
            else:
                raise AssertionError("expected GradingError")
            assert review_state(db, topic_a1) == (1, due1, cycle1)

            # Retry exact boundary score=60 on q_rev1 -> advances stage 1 -> 2 (+3d), rotates cycle_id.
            store_attempt(
                db, owner_id=owner_a, question_id=q_rev1.id, document_id=doc_a1,
                answer="Good enough 60", graded=make_grade(60.0, chunks_a1[0]), now=t2,
            )
            rev2 = review_state(db, topic_a1)
            assert rev2 is not None
            stage2, due2, cycle2 = rev2
            assert stage2 == 2 and due2 == t2 + timedelta(days=3) and cycle2 != cycle1

            # Replaying q_rev1 immediately is rejected with review_stale.
            try:
                store_attempt(
                    db, owner_id=owner_a, question_id=q_rev1.id, document_id=doc_a1,
                    answer="Replay q_rev1", graded=make_grade(90.0, chunks_a1[0]), now=t2,
                )
            except ReviewError as err:
                assert err.code == "review_stale"
            else:
                raise AssertionError("expected review_stale on immediate replay")

            # 5. Stage 2 -> Stage 3 (+7d), Stage 3 -> Stage 3 (+7d), then < 60 reset (+1d).
            t3 = clock.set(due2)
            # Even when cycle2 is due, stale earlier-cycle q_rev1 cannot consume cycle2!
            try:
                store_attempt(
                    db, owner_id=owner_a, question_id=q_rev1.id, document_id=doc_a1,
                    answer="Stale q_rev1", graded=make_grade(100.0, chunks_a1[0]), now=t3,
                )
            except ReviewError as err:
                assert err.code == "review_stale"
            else:
                raise AssertionError("stale earlier-cycle review consumed newer cycle")

            q_rev2 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="paraphrase", language="en", mode="review", now=t3,
                client=ScriptedClient([q_reply("Explain the link between NADPH synthesis and sugar assembly.", chunks_a1)], [q_verdict()]),
            )
            store_attempt(
                db, owner_id=owner_a, question_id=q_rev2.id, document_id=doc_a1,
                answer="Pass stage 2", graded=make_grade(80.0, chunks_a1[0]), now=t3,
            )
            rev3 = review_state(db, topic_a1)
            assert rev3 is not None and rev3[0] == 3 and rev3[1] == t3 + timedelta(days=7)

            t4 = clock.set(rev3[1])
            q_rev3 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="counterfactual", language="en", mode="review", now=t4,
                client=ScriptedClient([q_reply("Suppose stroma reactions stall; which energy carriers decline?", chunks_a1)], [q_verdict()]),
            )
            grade_attempt(
                db, owner_id=owner_a, question_id=q_rev3.id,
                answer="ATP and NADPH power sugar synthesis in the stroma.", now=t4,
                client=ScriptedClient([g_reply(("met", "met"), chunks_a1)], [g_verdict()]),
            )
            rev4 = review_state(db, topic_a1)
            assert rev4 is not None and rev4[0] == 3 and rev4[1] == t4 + timedelta(days=7)

            # Fail at stage 3 with score 59 -> resets to stage 1 (+1d).
            t5 = clock.set(rev4[1])
            q_rev4 = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="error_diagnosis", language="en", mode="review", now=t5,
                client=ScriptedClient([q_reply("Identify the flaw in assuming oxygen comes from carbon dioxide.", chunks_a1)], [q_verdict()]),
            )
            store_attempt(
                db, owner_id=owner_a, question_id=q_rev4.id, document_id=doc_a1,
                answer="Fail stage 3", graded=make_grade(59.0, chunks_a1[0]), now=t5,
            )
            rev5 = review_state(db, topic_a1)
            assert rev5 is not None and rev5[0] == 1 and rev5[1] == t5 + timedelta(days=1)

            # 6. Concurrent attempts race on the same due review question: at most one completes.
            t6 = clock.set(rev5[1])
            q_race = create_question(
                db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                kind="causal", language="en", mode="review", now=t6,
                client=ScriptedClient([q_reply("Why do thylakoid outputs drive Calvin cycle productivity?", chunks_a1)], [q_verdict()]),
            )

            def sync_attempt(answer_text: str) -> str:
                with psycopg.connect(dsn, sslmode="require", autocommit=True) as wconn:
                    try:
                        store_attempt(
                            wconn, owner_id=owner_a, question_id=q_race.id, document_id=doc_a1,
                            answer=answer_text, graded=make_grade(80.0, chunks_a1[0]), now=t6,
                        )
                        return "ok"
                    except ReviewError as err:
                        return err.code

            outcomes = sorted(
                await asyncio.gather(
                    asyncio.to_thread(sync_attempt, "Race A"),
                    asyncio.to_thread(sync_attempt, "Race B"),
                )
            )
            assert outcomes == ["ok", "review_stale"], f"unexpected concurrency race outcomes: {outcomes}"
            race_attempts = db.execute("select count(*) from public.attempts where question_id = %s", (q_race.id,)).fetchone()
            assert race_attempts == (1,), f"expected 1 stored attempt, got {race_attempts}"
            rev6 = review_state(db, topic_a1)
            assert rev6 is not None and rev6[0] == 2 and rev6[1] == t6 + timedelta(days=3)

            # 7. Queue ordering, document scoping, pagination, and two-user isolation.
            # Make doc_a2 weak BEFORE due6 (at t0), so its due_at (t0 + 1d) precedes rev6 (t6 + 3d).
            q_a2_1 = create_question(
                db, document_id=doc_a2, owner_id=owner_a, topic_id=topic_a2,
                kind="causal", language="en", mode="practice", now=t0,
                client=ScriptedClient([q_reply("A2 Q1?", chunks_a2)], [q_verdict()]),
            )
            store_attempt(db, owner_id=owner_a, question_id=q_a2_1.id, document_id=doc_a2, answer="a", graded=make_grade(0.0, chunks_a2[0]), now=t0)
            q_a2_2 = create_question(
                db, document_id=doc_a2, owner_id=owner_a, topic_id=topic_a2,
                kind="paraphrase", language="en", mode="practice", now=t0,
                client=ScriptedClient([q_reply("A2 Q2?", chunks_a2)], [q_verdict()]),
            )
            store_attempt(db, owner_id=owner_a, question_id=q_a2_2.id, document_id=doc_a2, answer="b", graded=make_grade(40.0, chunks_a2[0]), now=t0)

            # Make doc_b weak for owner_b.
            q_b_1 = create_question(
                db, document_id=doc_b, owner_id=owner_b, topic_id=topic_b,
                kind="causal", language="en", mode="practice", now=t0,
                client=ScriptedClient([q_reply("B Q1?", chunks_b)], [q_verdict()]),
            )
            store_attempt(db, owner_id=owner_b, question_id=q_b_1.id, document_id=doc_b, answer="a", graded=make_grade(0.0, chunks_b[0]), now=t0)
            q_b_2 = create_question(
                db, document_id=doc_b, owner_id=owner_b, topic_id=topic_b,
                kind="paraphrase", language="en", mode="practice", now=t0,
                client=ScriptedClient([q_reply("B Q2?", chunks_b)], [q_verdict()]),
            )
            store_attempt(db, owner_id=owner_b, question_id=q_b_2.id, document_id=doc_b, answer="b", graded=make_grade(0.0, chunks_b[0]), now=t0)

            # Cross-owner question creation and completion are denied.
            try:
                create_question(
                    db, document_id=doc_a2, owner_id=owner_b, topic_id=topic_a2,
                    kind="causal", language="en", mode="review", now=t6,
                    client=ScriptedClient([q_reply("Cross owner?", chunks_a2)], [q_verdict()]),
                )
            except RetrievalError:
                pass
            else:
                raise AssertionError("cross-owner review question creation succeeded")

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # Advance clock so doc_a2 is due while rev6 (t6+3d) is still in the future.
                all_a = await client.get("/reviews", headers=auth_a)
                assert all_a.status_code == 200 and len(all_a.json()) == 2
                assert [row["document_id"] for row in all_a.json()] == [str(doc_a2), str(doc_a1)]
                assert [row["is_due"] for row in all_a.json()] == [True, False]

                due_a = await client.get("/reviews?due_only=true", headers=auth_a)
                assert due_a.status_code == 200 and [row["document_id"] for row in due_a.json()] == [str(doc_a2)]

                scoped_a1 = await client.get(f"/reviews?document_id={doc_a1}", headers=auth_a)
                assert scoped_a1.status_code == 200 and [row["document_id"] for row in scoped_a1.json()] == [str(doc_a1)]

                paged = await client.get("/reviews?limit=1&offset=1", headers=auth_a)
                assert paged.status_code == 200 and [row["document_id"] for row in paged.json()] == [str(doc_a1)]

                # Cross-owner GET /reviews?document_id=doc_a1 -> 404; owner_b only sees doc_b.
                cross_doc = await client.get(f"/reviews?document_id={doc_a1}", headers=auth_b)
                assert cross_doc.status_code == 404
                only_b = await client.get("/reviews", headers=auth_b)
                assert only_b.status_code == 200 and [row["document_id"] for row in only_b.json()] == [str(doc_b)]

            # 8. Deleting doc_a1 removes its reviews while keeping doc_a2 intact.
            db.execute("delete from public.documents where id = %s and owner_id = %s", (doc_a1, owner_a))
            assert review_state(db, topic_a1) is None
            assert review_state(db, topic_a2) is not None

        print("check_reviews passed")
    finally:
        with psycopg.connect(dsn, sslmode="require", autocommit=True) as cleanup_db:
            for doc_id in docs_to_clean:
                cleanup_db.execute("delete from public.documents where id = %s", (doc_id,))
            for uid in (owner_a, owner_b):
                if uid is not None:
                    cleanup_db.execute("delete from auth.users where id = %s", (uid,))


if __name__ == "__main__":
    asyncio.run(run())
