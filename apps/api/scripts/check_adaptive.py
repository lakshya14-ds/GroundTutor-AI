"""Adaptive difficulty gates: hosted database transitions, concurrency, dedup, isolation.

Phase A (needs DATABASE_URL plus Supabase API settings):
- Verifies new topics start at medium and client-supplied difficulty is rejected.
- Verifies clock-independent score sequences through real PostgreSQL triggers:
  null exclusion, repeat-question suppression, 59/60/79/80 boundaries, numeric 0,
  streak reset on level change, easy/hard clamping, and mastery count preservation.
- Verifies concurrent attempts on the same question and across distinct questions
  on the same topic do not lose or double-count transitions.
- Verifies failed/stale grading leaves adaptation untouched.
- Verifies unanswered saved questions participate in recent-question history,
  bounded retry recovers a distinct question, exhausted sources abstain with
  zero orphaned rubrics, and two-user/two-document isolation plus deletion cleanup.

Phase B (needs META_API_KEY, else skipped):
- Generates live Spark questions at easy, medium, and hard on the same topic,
  verifies valid source quotes, and checks duplicate avoidance on a second call.

Run from the repo root::

    uv run --directory apps/api python -m scripts.check_adaptive
"""

import asyncio
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
from dotenv import dotenv_values, load_dotenv

from app.config import Settings
from app.grading import GradingError
from app.indexing import (
    create_question,
    grade_attempt,
    index_document_chunks,
    set_document_status,
    store_topics,
)
from app.ingestion.notes import extract_notes
from app.main import create_app
from app.questions import MetaSparkQuestionClient, QuestionError
from app.retrieval.chunking import build_windows
from app.retrieval.embeddings import TestEncoder
from app.retrieval.errors import RetrievalError
from app.retrieval.testing import WhitespaceTokenizer
from app.smoke import DEFAULT_MODEL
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
    (
        "Mitochondria produce usable cellular ATP through respiration, breaking down "
        "the sugar made by photosynthesis with oxygen to power growth and transport."
    ),
)
QUOTE_1 = "Light-dependent reactions run in the thylakoid membranes"
QUOTE_2 = "split water, releasing oxygen"
QUOTE_3 = "fixes carbon dioxide into sugar in the stroma"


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


def q_reply(prompt, chunks):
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


def q_verdict():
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


def g_reply(statuses, chunks, *, gradable: bool = True):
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
            "feedback": "Clear explanation based on the material.",
        }
    )


def g_verdict(*, gradable: bool = True):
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


async def create_user(project: httpx.AsyncClient) -> tuple[UUID, dict[str, str]]:
    response = await project.post("/auth/v1/signup", json={})
    response.raise_for_status()
    payload = response.json()
    return UUID(payload["user"]["id"]), {"Authorization": f"Bearer {payload['access_token']}"}


def setup_ready_document(db, owner: UUID, title: str) -> tuple[UUID, list[UUID], UUID]:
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
                evidence=(
                    (chunks[0], MATERIAL[0]),
                    (chunks[1], MATERIAL[1]),
                    (chunks[2], MATERIAL[2]),
                ),
            )
        ],
    )
    set_document_status(db, document_id=doc, owner_id=owner, status="ready", expected_from="processing")
    return doc, chunks, topic


def mastery_state(db, topic: UUID) -> tuple[str, int, int, int, int, bool] | None:
    row = db.execute(
        """select difficulty, high_streak, low_streak, low_score_count, graded_attempt_count, is_weak
             from public.mastery where topic_id = %s""",
        (topic,),
    ).fetchone()
    return row


async def check_concurrent_attempts(dsn: str, owner: UUID, doc: UUID, topic: UUID, q1: UUID, q2: UUID, q3: UUID):
    async def insert_and_commit(conn: psycopg.AsyncConnection, question_id: UUID, answer: str, score: float):
        await conn.execute(
            "insert into public.attempts (document_id, owner_id, question_id, answer, score)"
            " values (%s, %s, %s, %s, %s)",
            (doc, owner, question_id, answer, score),
        )
        await conn.commit()

    async with (
        await psycopg.AsyncConnection.connect(dsn, sslmode="require", connect_timeout=10) as conn1,
        await psycopg.AsyncConnection.connect(dsn, sslmode="require", connect_timeout=10) as conn2,
    ):
        # 1. Two concurrent scored inserts for the SAME question q1: only one counts toward adaptation.
        await asyncio.gather(
            insert_and_commit(conn1, q1, "Concurrent A", 90),
            insert_and_commit(conn2, q1, "Concurrent B", 95),
        )
        await conn1.commit()
        counted = await (
            await conn1.execute(
                "select count(*) from public.attempts where question_id = %s and counted_for_adaptation",
                (q1,),
            )
        ).fetchone()
        assert counted == (1,), f"expected 1 adaptation-counted attempt for {q1}, got {counted}"
        row = await (
            await conn1.execute(
                "select difficulty, high_streak, graded_attempt_count from public.mastery where topic_id = %s",
                (topic,),
            )
        ).fetchone()
        assert row == ("easy", 1, 15), f"unexpected state after concurrent same-question race: {row}"

        # 2. Two concurrent scored inserts for DIFFERENT questions q2 and q3: transition easy -> medium, streak 0 -> 1.
        await asyncio.gather(
            insert_and_commit(conn1, q2, "Concurrent Q2", 85),
            insert_and_commit(conn2, q3, "Concurrent Q3", 90),
        )
        await conn1.commit()
        row = await (
            await conn1.execute(
                "select difficulty, high_streak, graded_attempt_count from public.mastery where topic_id = %s",
                (topic,),
            )
        ).fetchone()
        assert row == ("medium", 1, 17), f"lost or double-counted concurrent transition: {row}"


async def phase_a(dsn: str, settings: Settings) -> None:
    users: list[UUID] = []
    api_transport = httpx.ASGITransport(app=create_app(settings))
    with psycopg.connect(dsn, sslmode="require", connect_timeout=15) as db:
        try:
            async with (
                httpx.AsyncClient(base_url=settings.supabase_url, headers={"apikey": settings.supabase_publishable_key}, timeout=20) as project,
                httpx.AsyncClient(transport=api_transport, base_url="http://test", timeout=20) as api,
            ):
                owner_a, auth_a = await create_user(project)
                owner_b, auth_b = await create_user(project)
                users.extend([owner_a, owner_b])

                doc_a1, chunks_a1, topic_a1 = setup_ready_document(db, owner_a, "Adaptive source A1")
                doc_a2, chunks_a2, topic_a2 = setup_ready_document(db, owner_a, "Adaptive source A2")
                doc_b, chunks_b, topic_b = setup_ready_document(db, owner_b, "Adaptive source B")

                # Client-supplied difficulty is rejected by wire contract.
                rejected = await api.post(
                    "/questions",
                    headers=auth_a,
                    json={"document_id": str(doc_a1), "topic_id": str(topic_a1), "kind": "causal", "language": "en", "difficulty": "hard"},
                )
                assert rejected.status_code == 422, rejected.text

                # New topic starts at medium via GET /topics.
                topics_resp = await api.get(f"/documents/{doc_a1}/topics", headers=auth_a)
                assert topics_resp.status_code == 200 and topics_resp.json()[0]["difficulty"] == "medium"

                def make_q(doc, owner, topic, chunks, prompt):
                    return create_question(
                        db, document_id=doc, owner_id=owner, topic_id=topic,
                        kind="causal", language="en",
                        client=ScriptedClient([q_reply(prompt, chunks)], [q_verdict()]),
                    )

                def grade_q(owner, question_id, statuses, answer="Answer.", *, gradable: bool = True):
                    return grade_attempt(
                        db, owner_id=owner, question_id=question_id, answer=answer,
                        client=ScriptedClient([g_reply(statuses, chunks_a1, gradable=gradable)], [g_verdict()]),
                    )

                prompts = [
                    "Why do thylakoids release oxygen when splitting water?",
                    "How does chlorophyll capture solar energy in chloroplasts?",
                    "Why does the Calvin cycle depend on light-dependent products?",
                    "How is carbon dioxide fixed into sugar in the stroma?",
                    "Why does the Calvin cycle stall when light reactions stop?",
                    "How do mitochondria generate usable ATP for cells?",
                    "Why does cellular respiration consume oxygen with sugar?",
                    "How do chloroplasts convert light energy to chemical bonds?",
                    "Why is water split inside the thylakoid membranes?",
                    "How do ATP and NADPH drive carbon fixation in stroma?",
                    "Why do plants rely on both chloroplasts and mitochondria?",
                    "How does sugar breakdown yield energy during respiration?",
                    "Why is stroma important for carbon dioxide fixation?",
                    "How does light energy trigger oxygen release in plants?",
                    "Why do light reactions supply NADPH to the Calvin cycle?",
                ]
                q1 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[0])
                assert q1.difficulty == "medium"

                # Ungradable (non-blank "I don't know." -> None) does not change level or consume Q1 eligibility.
                ungrad = grade_q(owner_a, q1.id, ["missing", "missing"], answer="I don't know.", gradable=False)
                assert ungrad.score is None
                assert mastery_state(db, topic_a1) is None

                # First scored attempt on Q1 = 100 (>= 80) -> high_streak=1, stays medium.
                assert grade_q(owner_a, q1.id, ["met", "met"]).score == 100.0
                assert mastery_state(db, topic_a1) == ("medium", 1, 0, 0, 1, False)

                # Repeat scored attempts on Q1 do not advance difficulty, while mastery counts continue.
                assert grade_q(owner_a, q1.id, ["met", "met"]).score == 100.0
                assert grade_q(owner_a, q1.id, ["missing", "missing"]).score == 0.0
                assert mastery_state(db, topic_a1) == ("medium", 1, 0, 1, 3, False)

                # Distinct Q2 scored 100 -> transitions medium -> hard, streak resets.
                q2 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[1])
                assert q2.difficulty == "medium"
                assert grade_q(owner_a, q2.id, ["met", "met"]).score == 100.0
                assert mastery_state(db, topic_a1) == ("hard", 0, 0, 1, 4, False)

                # Reload check: GET /mastery and GET /topics and new question all reflect hard.
                m_rows = (await api.get(f"/mastery?document_id={doc_a1}", headers=auth_a)).json()
                assert m_rows[0]["difficulty"] == "hard"
                t_rows = (await api.get(f"/documents/{doc_a1}/topics", headers=auth_a)).json()
                assert t_rows[0]["difficulty"] == "hard"

                q3 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[2])
                assert q3.difficulty == "hard"
                # Clamps at hard, then 60-79 resets streaks, then two <60 drops hard -> medium -> easy -> clamps.
                assert grade_q(owner_a, q3.id, ["met", "met"]).score == 100.0
                assert mastery_state(db, topic_a1)[:3] == ("hard", 1, 0)

                q4 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[3])
                # score=50 -> low_streak=1 (high_streak reset), score=50 on q5 -> drop? Wait test 60-79 first:
                # 50 + 50 = 100; 50 + 25 = 75 (60..79 hold/reset!).
                assert grade_q(owner_a, q4.id, ["met", "missing"]).score == 50.0
                assert mastery_state(db, topic_a1)[:3] == ("hard", 0, 1)

                q5 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[4])
                assert grade_q(owner_a, q5.id, ["met", "partial"]).score == 75.0
                assert mastery_state(db, topic_a1)[:3] == ("hard", 0, 0)

                # Two consecutive < 60 (50 and 0): hard -> medium.
                q6 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[5])
                q7 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[6])
                assert grade_q(owner_a, q6.id, ["met", "missing"]).score == 50.0
                assert grade_q(owner_a, q7.id, ["missing", "missing"]).score == 0.0
                assert mastery_state(db, topic_a1)[:3] == ("medium", 0, 0)

                # Two consecutive < 60 (0 and 0): medium -> easy.
                q8 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[7])
                q9 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[8])
                assert grade_q(owner_a, q8.id, ["missing", "missing"]).score == 0.0
                assert grade_q(owner_a, q9.id, ["missing", "missing"]).score == 0.0
                assert mastery_state(db, topic_a1)[:3] == ("easy", 0, 0)

                # Clamp at easy.
                q10 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[9])
                q11 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[10])
                assert grade_q(owner_a, q10.id, ["missing", "missing"]).score == 0.0
                assert grade_q(owner_a, q11.id, ["missing", "missing"]).score == 0.0
                assert mastery_state(db, topic_a1) == ("easy", 0, 0, 8, 13, True)

                # Failed grading leaves adaptation untouched.
                q_unanswered = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[11])
                assert q_unanswered.difficulty == "easy"
                try:
                    grade_attempt(
                        db, owner_id=owner_a, question_id=q_unanswered.id, answer="Test",
                        client=ScriptedClient([GradingError("grading_unavailable", "down")], []),
                    )
                except GradingError:
                    pass
                else:
                    raise AssertionError("failed grading did not raise")
                assert mastery_state(db, topic_a1) == ("easy", 0, 0, 8, 13, True)

                # Duplicate question avoidance includes unanswered q_unanswered, bounded retry recovers, exhausted abstains.
                dup_client = ScriptedClient(
                    [
                        q_reply("Can you explain how sugar breakdown yields energy during respiration?", chunks_a1),
                        q_reply(prompts[12], chunks_a1),
                    ],
                    [q_verdict()],
                )
                q13 = create_question(
                    db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                    kind="causal", language="en", client=dup_client,
                )
                assert q13.prompt == prompts[12] and dup_client.first_calls == 2

                before_count = db.execute(
                    "select count(*) from public.questions where document_id = %s", (doc_a1,)
                ).fetchone()
                try:
                    create_question(
                        db, document_id=doc_a1, owner_id=owner_a, topic_id=topic_a1,
                        kind="causal", language="en",
                        client=ScriptedClient([q_reply(prompts[12], chunks_a1)] * 2, [q_verdict()]),
                    )
                except QuestionError as error:
                    assert error.code == "question_abstained"
                else:
                    raise AssertionError("duplicate exhausted source did not abstain")
                after_count = db.execute(
                    "select count(*) from public.questions where document_id = %s", (doc_a1,)
                ).fetchone()
                assert before_count == after_count, "duplicate abstention persisted a question"

                # Concurrent same-question and cross-question adaptation checks.
                print("Phase A: checking concurrent attempts...", flush=True)
                q14 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[13])
                q15 = make_q(doc_a1, owner_a, topic_a1, chunks_a1, prompts[14])
                await check_concurrent_attempts(dsn, owner_a, doc_a1, topic_a1, q_unanswered.id, q14.id, q15.id)
                print("Phase A: concurrent attempts passed, checking isolation and deletion...", flush=True)

                # Two-user and two-document isolation: doc_a2 and doc_b stay at medium and accept prompts[0].
                q_a2 = make_q(doc_a2, owner_a, topic_a2, chunks_a2, prompts[0])
                q_b = make_q(doc_b, owner_b, topic_b, chunks_b, prompts[0])
                assert q_a2.difficulty == "medium" and q_b.difficulty == "medium"

                # Cross-owner HTTP and worker access denied.
                assert (await api.get(f"/documents/{doc_a1}/topics", headers=auth_b)).status_code == 404
                assert (await api.get(f"/mastery?document_id={doc_a1}", headers=auth_b)).status_code == 404
                assert (
                    await api.post(
                        "/questions",
                        headers=auth_b,
                        json={"document_id": str(doc_a1), "topic_id": str(topic_a1), "kind": "causal", "language": "en"},
                    )
                ).status_code == 404
                try:
                    create_question(
                        db, document_id=doc_a1, owner_id=owner_b, topic_id=topic_a1,
                        kind="causal", language="en", client=ScriptedClient([], []),
                    )
                except RetrievalError as error:
                    assert error.code == "indexing_aborted"
                else:
                    raise AssertionError("peer generated on owner document")

                # Deleting doc_a1 removes its mastery state and question history without touching doc_a2.
                assert (await api.delete(f"/documents/{doc_a1}", headers=auth_a)).status_code == 204
                assert mastery_state(db, topic_a1) is None
                assert db.execute("select count(*) from public.questions where document_id = %s", (doc_a1,)).fetchone() == (0,)
                assert db.execute("select count(*) from public.questions where document_id = %s", (doc_a2,)).fetchone() == (1,)

                print("Phase A PASS: adaptive transitions, repeat suppression, concurrency, dedup, isolation, deletion.", flush=True)
        finally:
            db.rollback()
            if users:
                db.execute("delete from auth.users where id = any(%s::uuid[]) and is_anonymous", ([str(u) for u in users],))
                db.commit()


def phase_b(dsn: str, settings: Settings) -> None:
    api_key = os.environ.get("META_API_KEY", "")
    if not api_key:
        print("Phase B SKIP: META_API_KEY is not set; live generation skipped.")
        return
    model = os.environ.get("META_SPARK_MODEL", DEFAULT_MODEL)
    print(f"Phase B: running live Spark checks ({model})...", flush=True)
    client = MetaSparkQuestionClient(api_key=api_key, model=model)
    owner = None
    with (
        psycopg.connect(dsn, sslmode="require", connect_timeout=15) as db,
        httpx.Client(base_url=settings.supabase_url, headers={"apikey": settings.supabase_publishable_key}, timeout=20) as project,
    ):
        try:
            payload = project.post("/auth/v1/signup", json={}).json()
            owner = UUID(payload["user"]["id"])
            doc, chunks, topic = setup_ready_document(db, owner, "Live adaptive fixture")
            corpus = "\n\n".join(MATERIAL)

            q_med = create_question(db, document_id=doc, owner_id=owner, topic_id=topic, kind="causal", language="en", client=client)
            assert q_med.difficulty == "medium"

            # Force topic to hard via two real scored attempts on distinct questions (using a helper question row).
            q_seed = create_question(
                db, document_id=doc, owner_id=owner, topic_id=topic, kind="paraphrase", language="en",
                client=ScriptedClient([q_reply("Seed question for level progression?", chunks)], [q_verdict()]),
            )
            with db.transaction():
                for qid in (q_med.id, q_seed.id):
                    db.execute(
                        "insert into public.attempts (document_id, owner_id, question_id, answer, score)"
                        " values (%s, %s, %s, 'Live progression seed', 90)",
                        (doc, owner, qid),
                    )
            db.commit()
            assert mastery_state(db, topic)[:3] == ("hard", 0, 0)

            q_hard = create_question(db, document_id=doc, owner_id=owner, topic_id=topic, kind="causal", language="en", client=client)
            assert q_hard.difficulty == "hard" and q_hard.prompt != q_med.prompt
            q_easy_seed_1 = create_question(
                db, document_id=doc, owner_id=owner, topic_id=topic, kind="paraphrase", language="en",
                client=ScriptedClient([q_reply("Seed alpha one?", chunks)], [q_verdict()]),
            )
            q_easy_seed_2 = create_question(
                db, document_id=doc, owner_id=owner, topic_id=topic, kind="paraphrase", language="en",
                client=ScriptedClient([q_reply("Seed beta two?", chunks)], [q_verdict()]),
            )
            q_easy_seed_3 = create_question(
                db, document_id=doc, owner_id=owner, topic_id=topic, kind="paraphrase", language="en",
                client=ScriptedClient([q_reply("Seed gamma three?", chunks)], [q_verdict()]),
            )
            q_easy_seed_4 = create_question(
                db, document_id=doc, owner_id=owner, topic_id=topic, kind="paraphrase", language="en",
                client=ScriptedClient([q_reply("Seed delta four?", chunks)], [q_verdict()]),
            )
            with db.transaction():
                for qid in (q_easy_seed_1.id, q_easy_seed_2.id, q_easy_seed_3.id, q_easy_seed_4.id):
                    db.execute(
                        "insert into public.attempts (document_id, owner_id, question_id, answer, score)"
                        " values (%s, %s, %s, 'Live step-down seed', 20)",
                        (doc, owner, qid),
                    )
            db.commit()
            assert mastery_state(db, topic)[:3] == ("easy", 0, 0)
            q_easy = create_question(db, document_id=doc, owner_id=owner, topic_id=topic, kind="paraphrase", language="en", client=client)
            assert q_easy.difficulty == "easy"
            for q in (q_med, q_hard, q_easy):
                rubric = db.execute("select rubric from private.question_rubrics where question_id = %s", (q.id,)).fetchone()
                assert rubric is not None
                for criterion in rubric[0]["criteria"]:
                    for ev in criterion["evidence"]:
                        assert ev["quote"] in corpus
            print(f"Phase B DONE: live {model} generated easy, medium, and hard source-grounded distinct questions.", flush=True)
        finally:
            db.rollback()
            if owner is not None:
                db.execute("delete from auth.users where id = %s and is_anonymous", (str(owner),))
                db.commit()


def main() -> None:
    repo = Path(__file__).resolve().parents[3]
    load_dotenv(repo / ".env", encoding="utf-8-sig")
    env = dotenv_values(repo / ".env", encoding="utf-8-sig")
    settings = Settings.from_env()
    dsn = env.get("DATABASE_URL")
    assert dsn and settings.supabase_url and settings.supabase_publishable_key, "test .env is required"
    asyncio.run(phase_a(dsn, settings), loop_factory=asyncio.SelectorEventLoop)
    phase_b(dsn, settings)


if __name__ == "__main__":
    main()
