"""Shared stateful fake Supabase (Auth, PostgREST, Storage) and Postgres connection.

Used by offline Pytest security suites and the deterministic Playwright backend so
authentication, ownership scoping, cascades, adaptive mastery, spaced repetition,
cookie/header isolation, and failure injection exercise the real FastAPI routes
and indexing seams with zero network dependency.
"""

from __future__ import annotations

import base64
import copy
import json
import math
import re
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
from psycopg import errors as pg_errors

from app.indexing import AdaptationState, apply_adaptation_step
from app.reviews import (
    ReviewSchedule,
    advance_review_schedule,
    ensure_utc,
    schedule_initial_review,
)
from app.supabase import NoopCookieJar


def make_test_jwt(user_id: UUID, *, exp_offset_s: int = 7200) -> str:
    """Create a synthetic unsigned JWT carrying valid Supabase claims for tests."""
    now = int(datetime.now(UTC).timestamp())
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "sub": str(user_id),
                    "aud": "authenticated",
                    "role": "authenticated",
                    "is_anonymous": True,
                    "iat": now,
                    "exp": now + exp_offset_s,
                }
            ).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    signature = base64.urlsafe_b64encode(f"sig-{user_id}".encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.{signature}"


def _norm_sql(sql: str) -> str:
    return " ".join(sql.lower().split())


def _as_uuid(val: Any) -> UUID:
    return val if isinstance(val, UUID) else UUID(str(val))


def _parse_vector(raw: Any) -> list[float]:
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, str):
        text = raw.strip().lstrip("[").rstrip("]")
        if not text:
            return []
        return [float(x) for x in text.split(",")]
    return []


def _cosine_distance(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 1.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 1.0
    return 1.0 - (dot / (na * nb))


@dataclass
class FakeUser:
    id: UUID
    token: str
    role: str = "authenticated"
    is_anonymous: bool = True
    email: str | None = None


@dataclass
class FaultResponse:
    status_code: int
    body: Any = None


@dataclass
class FaultQueue:
    """Queued one-shot or sticky failure injectors for controlled seam tests."""

    auth: list[FaultResponse | Exception] = field(default_factory=list)
    rest: list[tuple[str, str, FaultResponse | Exception]] = field(default_factory=list)
    storage: list[tuple[str, str, FaultResponse | Exception]] = field(default_factory=list)
    db: list[tuple[str, Exception]] = field(default_factory=list)

    def pop_auth(self) -> FaultResponse | Exception | None:
        return self.auth.pop(0) if self.auth else None

    def pop_rest(self, method: str, path: str) -> FaultResponse | Exception | None:
        for idx, (m_prefix, p_sub, effect) in enumerate(self.rest):
            if method.upper().startswith(m_prefix.upper()) and p_sub in path:
                self.rest.pop(idx)
                return effect
        return None

    def pop_storage(self, method: str, path: str) -> FaultResponse | Exception | None:
        for idx, (m_prefix, p_sub, effect) in enumerate(self.storage):
            if method.upper().startswith(m_prefix.upper()) and p_sub in path:
                self.storage.pop(idx)
                return effect
        return None

    def pop_db(self, sql_norm: str) -> Exception | None:
        for idx, (sub, exc) in enumerate(self.db):
            if sub.lower() in sql_norm:
                self.db.pop(idx)
                return exc
        return None


class FakeStore:
    """In-memory multi-tenant state modeling Postgres tables, triggers, RLS, and Storage."""

    def __init__(self, *, now: datetime | None = None) -> None:
        self.lock = RLock()
        self._now = ensure_utc(now) if now is not None else datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
        self.users_by_token: dict[str, FakeUser] = {}
        self.users_by_id: dict[UUID, FakeUser] = {}
        self.storage_objects: dict[str, bytes] = {}
        self.documents: dict[UUID, dict[str, Any]] = {}
        self.chunks: dict[UUID, dict[str, Any]] = {}
        self.topics: dict[UUID, dict[str, Any]] = {}
        self.topic_evidence: list[tuple[UUID, UUID, UUID, UUID]] = []
        self.questions: dict[UUID, dict[str, Any]] = {}
        self.question_rubrics: dict[UUID, dict[str, Any]] = {}
        self.attempts: list[dict[str, Any]] = []
        self.mastery: dict[UUID, dict[str, Any]] = {}
        self.reviews: dict[UUID, dict[str, Any]] = {}
        self.ocr_pages: dict[tuple[UUID, UUID, int], dict[str, Any]] = {}
        self.advisory_locks: set[str] = set()
        self.faults = FaultQueue()
        self.emit_set_cookie: str | None = None
        self.seen_cookies: list[str] = []
        self.seen_auth_requests: list[tuple[str, str, str | None]] = []

    def now(self) -> datetime:
        with self.lock:
            return self._now

    def set_now(self, value: datetime) -> None:
        with self.lock:
            self._now = ensure_utc(value)

    def advance(self, **delta: Any) -> datetime:
        with self.lock:
            self._now = self._now + timedelta(**delta)
            return self._now

    def add_user(
        self,
        *,
        user_id: UUID | None = None,
        token: str | None = None,
        role: str = "authenticated",
    ) -> FakeUser:
        with self.lock:
            uid = user_id or uuid4()
            tok = token or make_test_jwt(uid)
            user = FakeUser(id=uid, token=tok, role=role)
            self.users_by_token[tok] = user
            self.users_by_id[uid] = user
            return user

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "documents": copy.deepcopy(self.documents),
                "chunks": copy.deepcopy(self.chunks),
                "topics": copy.deepcopy(self.topics),
                "topic_evidence": list(self.topic_evidence),
                "questions": copy.deepcopy(self.questions),
                "question_rubrics": copy.deepcopy(self.question_rubrics),
                "attempts": copy.deepcopy(self.attempts),
                "mastery": copy.deepcopy(self.mastery),
                "reviews": copy.deepcopy(self.reviews),
                "ocr_pages": copy.deepcopy(self.ocr_pages),
            }

    def restore(self, state: dict[str, Any]) -> None:
        with self.lock:
            self.documents = state["documents"]
            self.chunks = state["chunks"]
            self.topics = state["topics"]
            self.topic_evidence = state["topic_evidence"]
            self.questions = state["questions"]
            self.question_rubrics = state["question_rubrics"]
            self.attempts = state["attempts"]
            self.mastery = state["mastery"]
            self.reviews = state["reviews"]
            self.ocr_pages = state["ocr_pages"]

    def cascade_delete_document(self, document_id: UUID, owner_id: UUID) -> dict[str, Any] | None:
        with self.lock:
            doc = self.documents.get(document_id)
            if doc is None or doc["owner_id"] != owner_id:
                return None
            removed = self.documents.pop(document_id)
            for key in [k for k, v in self.chunks.items() if v["document_id"] == document_id]:
                del self.chunks[key]
            topic_ids = {k for k, v in self.topics.items() if v["document_id"] == document_id}
            for tid in topic_ids:
                self.topics.pop(tid, None)
                self.mastery.pop(tid, None)
                self.reviews.pop(tid, None)
            self.topic_evidence = [e for e in self.topic_evidence if e[2] != document_id]
            q_ids = {k for k, v in self.questions.items() if v["document_id"] == document_id}
            for qid in q_ids:
                self.questions.pop(qid, None)
                self.question_rubrics.pop(qid, None)
            self.attempts = [a for a in self.attempts if a["document_id"] != document_id]
            for key in [k for k in self.ocr_pages if k[0] == document_id]:
                del self.ocr_pages[key]
            return removed

    def counts_for_document(self, document_id: UUID) -> dict[str, int]:
        with self.lock:
            return {
                "documents": int(document_id in self.documents),
                "chunks": sum(1 for v in self.chunks.values() if v["document_id"] == document_id),
                "topics": sum(1 for v in self.topics.values() if v["document_id"] == document_id),
                "topic_evidence": sum(1 for e in self.topic_evidence if e[2] == document_id),
                "questions": sum(1 for v in self.questions.values() if v["document_id"] == document_id),
                "question_rubrics": sum(
                    1 for qid in self.question_rubrics if qid in self.questions and self.questions[qid]["document_id"] == document_id
                )
                if document_id in self.documents
                else sum(
                    1
                    for qid in self.question_rubrics
                    if self.questions.get(qid, {}).get("document_id") == document_id
                ),
                "attempts": sum(1 for a in self.attempts if a["document_id"] == document_id),
                "mastery": sum(1 for m in self.mastery.values() if m["document_id"] == document_id),
                "reviews": sum(1 for r in self.reviews.values() if r["document_id"] == document_id),
                "ocr_pages": sum(1 for k in self.ocr_pages if k[0] == document_id),
            }

    def counts_for_owner(self, owner_id: UUID) -> dict[str, int]:
        with self.lock:
            owned_q = {qid for qid, q in self.questions.items() if q["owner_id"] == owner_id}
            return {
                "documents": sum(1 for d in self.documents.values() if d["owner_id"] == owner_id),
                "chunks": sum(1 for c in self.chunks.values() if c["owner_id"] == owner_id),
                "topics": sum(1 for t in self.topics.values() if t["owner_id"] == owner_id),
                "topic_evidence": sum(1 for e in self.topic_evidence if e[3] == owner_id),
                "questions": len(owned_q),
                "question_rubrics": sum(1 for qid in owned_q if qid in self.question_rubrics),
                "attempts": sum(1 for a in self.attempts if a["owner_id"] == owner_id),
                "mastery": sum(1 for m in self.mastery.values() if m["owner_id"] == owner_id),
                "reviews": sum(1 for r in self.reviews.values() if r["owner_id"] == owner_id),
                "ocr_pages": sum(1 for k in self.ocr_pages if k[1] == owner_id),
                "storage": sum(1 for path in self.storage_objects if path.startswith(f"{owner_id}/")),
            }


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, rowcount: int = 0) -> None:
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None:
        raise NotImplementedError


class _BatchCursor(_FakeCursor):
    def __init__(self, conn: FakeDbConnection) -> None:
        super().__init__()
        self._conn = conn

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None:
        for params in seq:
            self._conn.execute(sql, params)


class FakeDbConnection:
    """Psycopg-compatible in-memory connection matching indexing/tutor/search SQL."""

    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self._tx_depth = 0
        self.commits = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    @contextmanager
    def transaction(self):
        snapshot = self.store.snapshot()
        self._tx_depth += 1
        try:
            yield self
        except BaseException:
            self.store.restore(snapshot)
            raise
        finally:
            self._tx_depth -= 1

    def commit(self) -> None:
        self.commits += 1

    def cursor(self) -> _BatchCursor:
        return _BatchCursor(self)

    def execute(self, statement: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
        sql = _norm_sql(statement)
        with self.store.lock:
            fault = self.store.faults.pop_db(sql)
            if fault is not None:
                raise fault
            return self._dispatch(sql, params)

    def _dispatch(self, sql: str, params: tuple[Any, ...]) -> _FakeCursor:
        s = self.store
        if "pg_try_advisory_lock" in sql:
            lock_key = str(params[0])
            return _FakeCursor([(lock_key not in s.advisory_locks,)])

        if sql == "select status from public.documents where id = %s and owner_id = %s":
            doc = s.documents.get(params[0])
            rows = [(doc["status"],)] if doc and doc["owner_id"] == params[1] else []
            return _FakeCursor(rows)

        if sql.startswith("select id from public.documents where id = %s and owner_id = %s"):
            doc = s.documents.get(params[0])
            rows = [(doc["id"],)] if doc and doc["owner_id"] == params[1] else []
            return _FakeCursor(rows)

        if sql.startswith("update public.documents set status = %s"):
            status, doc_id, owner_id, expected_from = params
            doc = s.documents.get(doc_id)
            if doc and doc["owner_id"] == owner_id and doc["status"] == expected_from:
                doc["status"] = status
                return _FakeCursor(rowcount=1)
            return _FakeCursor(rowcount=0)

        if sql == "delete from public.chunks where document_id = %s and owner_id = %s":
            doc_id, owner_id = params
            victim_ids = [
                k for k, v in s.chunks.items() if v["document_id"] == doc_id and v["owner_id"] == owner_id
            ]
            for k in victim_ids:
                del s.chunks[k]
            return _FakeCursor(rowcount=len(victim_ids))

        if sql.startswith("insert into public.chunks"):
            cid, doc_id, owner_id, ordinal, page_number, paragraph_number, content, emb = params
            cid_u, doc_u, owner_u = _as_uuid(cid), _as_uuid(doc_id), _as_uuid(owner_id)
            s.chunks[cid_u] = {
                "id": cid_u,
                "document_id": doc_u,
                "owner_id": owner_u,
                "ordinal": ordinal,
                "page_number": page_number,
                "paragraph_number": paragraph_number,
                "content": content,
                "embedding": _parse_vector(emb),
            }
            return _FakeCursor(rowcount=1)

        if sql == "delete from public.topics where document_id = %s and owner_id = %s":
            doc_id, owner_id = params
            tids = [k for k, v in s.topics.items() if v["document_id"] == doc_id and v["owner_id"] == owner_id]
            for tid in tids:
                del s.topics[tid]
                s.mastery.pop(tid, None)
                s.reviews.pop(tid, None)
            s.topic_evidence = [e for e in s.topic_evidence if not (e[2] == doc_id and e[3] == owner_id)]
            return _FakeCursor(rowcount=len(tids))

        if sql.startswith("insert into public.topics"):
            tid, doc_id, owner_id, title = params
            tid_u, doc_u, owner_u = _as_uuid(tid), _as_uuid(doc_id), _as_uuid(owner_id)
            s.topics[tid_u] = {"id": tid_u, "document_id": doc_u, "owner_id": owner_u, "title": title}
            return _FakeCursor(rowcount=1)

        if sql.startswith("insert into public.topic_evidence"):
            tid, cid, doc_id, owner_id = params
            tid_u, cid_u, doc_u, owner_u = _as_uuid(tid), _as_uuid(cid), _as_uuid(doc_id), _as_uuid(owner_id)
            chunk = s.chunks.get(cid_u)
            if chunk is None or chunk["document_id"] != doc_u or chunk["owner_id"] != owner_u:
                raise pg_errors.ForeignKeyViolation("missing chunk")
            s.topic_evidence.append((tid_u, cid_u, doc_u, owner_u))
            return _FakeCursor(rowcount=1)

        if sql.startswith("select title from public.topics"):
            tid, doc_id, owner_id = params
            t = s.topics.get(tid)
            if t and t["document_id"] == doc_id and t["owner_id"] == owner_id:
                return _FakeCursor([(t["title"],)])
            return _FakeCursor([])

        if sql.startswith("select id from public.topics"):
            tid, doc_id, owner_id = params
            t = s.topics.get(tid)
            if t and t["document_id"] == doc_id and t["owner_id"] == owner_id:
                return _FakeCursor([(t["id"],)])
            return _FakeCursor([])

        if "from public.topic_evidence e" in sql:
            tid, doc_id, owner_id, _, _ = params
            rows = []
            seen: set[UUID] = set()
            for e_tid, e_cid, e_doc, e_owner in s.topic_evidence:
                if e_tid == tid and e_doc == doc_id and e_owner == owner_id and e_cid not in seen:
                    c = s.chunks.get(e_cid)
                    if c and c["document_id"] == doc_id and c["owner_id"] == owner_id:
                        seen.add(e_cid)
                        rows.append((c["id"], c["page_number"], c["paragraph_number"], c["content"]))
            return _FakeCursor(rows)

        if sql.startswith("select id, page_number, paragraph_number, content from public.chunks where id = %s"):
            cid, doc_id, owner_id = params
            c = s.chunks.get(cid)
            if c and c["document_id"] == doc_id and c["owner_id"] == owner_id:
                return _FakeCursor([(c["id"], c["page_number"], c["paragraph_number"], c["content"])])
            return _FakeCursor([])

        if sql.startswith("select difficulty from public.mastery"):
            tid, doc_id, owner_id = params
            m = s.mastery.get(tid)
            if m and m["document_id"] == doc_id and m["owner_id"] == owner_id:
                return _FakeCursor([(m["difficulty"],)])
            return _FakeCursor([])

        if sql.startswith("select cycle_id, due_at from public.reviews"):
            owner_id, doc_id, tid = params
            r = s.reviews.get(tid)
            if r and r["owner_id"] == owner_id and r["document_id"] == doc_id:
                return _FakeCursor([(r["cycle_id"], r["due_at"])])
            return _FakeCursor([])

        if sql.startswith("select prompt from public.questions"):
            owner_id, doc_id, tid, limit = params
            qs = [
                q
                for q in s.questions.values()
                if q["owner_id"] == owner_id and q["document_id"] == doc_id and q["topic_id"] == tid
            ]
            qs.sort(key=lambda q: (q["created_at"], str(q["id"])), reverse=True)
            return _FakeCursor([(q["prompt"],) for q in qs[:limit]])

        if sql.startswith("select id from public.chunks where id = any(%s)"):
            wanted, doc_id, owner_id = params
            wanted_set = {_as_uuid(x) for x in wanted}
            doc_u, owner_u = _as_uuid(doc_id), _as_uuid(owner_id)
            rows = [
                (c["id"],)
                for c in s.chunks.values()
                if c["id"] in wanted_set and c["document_id"] == doc_u and c["owner_id"] == owner_u
            ]
            return _FakeCursor(rows)

        if sql.startswith("insert into public.questions"):
            qid, doc_id, owner_id, tid, kind, lang, diff, prompt, review_cycle_id = params
            qid_u, doc_u, owner_u, tid_u = _as_uuid(qid), _as_uuid(doc_id), _as_uuid(owner_id), _as_uuid(tid)
            s.questions[qid_u] = {
                "id": qid_u,
                "document_id": doc_u,
                "owner_id": owner_u,
                "topic_id": tid_u,
                "kind": kind,
                "language": lang,
                "difficulty": diff,
                "prompt": prompt,
                "review_cycle_id": _as_uuid(review_cycle_id) if review_cycle_id is not None else None,
                "created_at": s.now(),
            }
            return _FakeCursor(rowcount=1)

        if sql.startswith("insert into private.question_rubrics"):
            qid, rubric_json = params
            s.question_rubrics[_as_uuid(qid)] = json.loads(rubric_json)
            return _FakeCursor(rowcount=1)

        if sql.startswith("select id, document_id, topic_id, kind, language, prompt, review_cycle_id from public.questions"):
            qid, owner_id = _as_uuid(params[0]), _as_uuid(params[1])
            q = s.questions.get(qid)
            if q and q["owner_id"] == owner_id:
                return _FakeCursor(
                    [(q["id"], q["document_id"], q["topic_id"], q["kind"], q["language"], q["prompt"], q["review_cycle_id"])]
                )
            return _FakeCursor([])

        if sql.startswith("select rubric from private.question_rubrics where question_id = %s"):
            qid = _as_uuid(params[0])
            r = s.question_rubrics.get(qid)
            return _FakeCursor([(r,)]) if r is not None else _FakeCursor([])

        if sql.startswith("select id, page_number, paragraph_number, content from public.chunks where id = any(%s)"):
            wanted, doc_id, owner_id = params
            wanted_set = {_as_uuid(x) for x in wanted}
            doc_u, owner_u = _as_uuid(doc_id), _as_uuid(owner_id)
            rows = [
                (c["id"], c["page_number"], c["paragraph_number"], c["content"])
                for c in s.chunks.values()
                if c["id"] in wanted_set and c["document_id"] == doc_u and c["owner_id"] == owner_u
            ]
            return _FakeCursor(rows)

        if sql.startswith("select topic_id, document_id, review_cycle_id from public.questions"):
            qid, owner_id = _as_uuid(params[0]), _as_uuid(params[1])
            q = s.questions.get(qid)
            if q and q["owner_id"] == owner_id:
                return _FakeCursor([(q["topic_id"], q["document_id"], q["review_cycle_id"])])
            return _FakeCursor([])

        if sql.startswith("select id, document_id, review_cycle_id from public.questions"):
            qid, doc_id, owner_id = _as_uuid(params[0]), _as_uuid(params[1]), _as_uuid(params[2])
            q = s.questions.get(qid)
            if q and q["document_id"] == doc_id and q["owner_id"] == owner_id:
                return _FakeCursor([(q["id"], q["document_id"], q["review_cycle_id"])])
            return _FakeCursor([])

        if sql.startswith("select id, content from public.chunks where id = any(%s)"):
            wanted, doc_id, owner_id = params
            wanted_set = {_as_uuid(x) for x in wanted}
            doc_u, owner_u = _as_uuid(doc_id), _as_uuid(owner_id)
            rows = [
                (c["id"], c["content"])
                for c in s.chunks.values()
                if c["id"] in wanted_set and c["document_id"] == doc_u and c["owner_id"] == owner_u
            ]
            return _FakeCursor(rows)

        if sql.startswith("insert into public.attempts"):
            attempt_id, doc_id, owner_id, qid, answer, score, feedback_json, created_at = params
            return self._apply_attempt_insert(
                _as_uuid(attempt_id), _as_uuid(doc_id), _as_uuid(owner_id), _as_uuid(qid), answer, score, feedback_json, created_at
            )

        if "ts_rank_cd(to_tsvector" in sql:
            q_text, owner_id, doc_id, _, limit = params
            owner_u, doc_u = _as_uuid(owner_id), _as_uuid(doc_id)
            terms = set(re.findall(r"[0-9a-zA-Z\u0900-\u097F]+", str(q_text).lower()))
            matches = []
            for c in s.chunks.values():
                if c["owner_id"] != owner_u or c["document_id"] != doc_u:
                    continue
                content_terms = set(re.findall(r"[0-9a-zA-Z\u0900-\u097F]+", c["content"].lower()))
                overlap = len(terms & content_terms)
                if overlap > 0:
                    matches.append((c["id"], float(overlap)))
            matches.sort(key=lambda item: (-item[1], str(item[0])))
            return _FakeCursor(matches[:limit])

        if "(embedding <=>" in sql:
            vec_raw, owner_id, doc_id, limit = params
            owner_u, doc_u = _as_uuid(owner_id), _as_uuid(doc_id)
            q_vec = _parse_vector(vec_raw)
            rows = []
            for c in s.chunks.values():
                if c["owner_id"] == owner_u and c["document_id"] == doc_u and c["embedding"]:
                    rows.append((c["id"], _cosine_distance(q_vec, c["embedding"])))
            rows.sort(key=lambda item: (item[1], str(item[0])))
            return _FakeCursor(rows[:limit])

        if sql.startswith("select id, document_id, ordinal, page_number, paragraph_number, content from public.chunks"):
            owner_id, doc_id, wanted = params
            owner_u, doc_u = _as_uuid(owner_id), _as_uuid(doc_id)
            wanted_set = {_as_uuid(x) for x in wanted}
            rows = [
                (c["id"], c["document_id"], c["ordinal"], c["page_number"], c["paragraph_number"], c["content"])
                for c in s.chunks.values()
                if c["owner_id"] == owner_u and c["document_id"] == doc_u and c["id"] in wanted_set
            ]
            return _FakeCursor(rows)

        if sql.startswith("select page_number, status, draft_text, uncertain_spans, confirmed_text from public.ocr_pages where document_id = %s and owner_id = %s order"):
            doc_id, owner_id = params
            pages = [
                (p["page_number"], p["status"], p["draft_text"], p["uncertain_spans"], p["confirmed_text"])
                for (d, o, _), p in sorted(s.ocr_pages.items(), key=lambda item: item[0][2])
                if d == doc_id and o == owner_id
            ]
            return _FakeCursor(pages)

        if sql.startswith("select page_number, status, draft_text, uncertain_spans, confirmed_text from public.ocr_pages where document_id = %s and owner_id = %s and page_number = %s"):
            doc_id, owner_id, page_number = params
            p = s.ocr_pages.get((doc_id, owner_id, page_number))
            if p is None:
                return _FakeCursor([])
            return _FakeCursor([(p["page_number"], p["status"], p["draft_text"], p["uncertain_spans"], p["confirmed_text"])])

        if sql.startswith("insert into public.ocr_pages"):
            doc_id, owner_id, page_number, status, draft_text, spans_json = params
            existing = s.ocr_pages.get((doc_id, owner_id, page_number))
            row = {
                "document_id": doc_id,
                "owner_id": owner_id,
                "page_number": page_number,
                "status": status,
                "draft_text": draft_text,
                "uncertain_spans": json.loads(spans_json) if isinstance(spans_json, str) else spans_json,
                "confirmed_text": None,
                "updated_at": s.now().isoformat(),
            }
            if existing is not None:
                row["confirmed_text"] = None
            s.ocr_pages[(doc_id, owner_id, page_number)] = row
            return _FakeCursor([(row["page_number"], row["status"], row["draft_text"], row["uncertain_spans"], row["confirmed_text"])])

        if sql.startswith("update public.ocr_pages set status = 'confirmed'"):
            confirmed_text, doc_id, owner_id, page_number = params
            row = s.ocr_pages[(doc_id, owner_id, page_number)]
            row["status"] = "confirmed"
            row["confirmed_text"] = confirmed_text
            row["updated_at"] = s.now().isoformat()
            return _FakeCursor([(row["page_number"], row["status"], row["draft_text"], row["uncertain_spans"], row["confirmed_text"])])

        if sql.startswith("update public.ocr_pages set status = 'skipped'"):
            doc_id, owner_id, page_number = params
            row = s.ocr_pages[(doc_id, owner_id, page_number)]
            row["status"] = "skipped"
            row["confirmed_text"] = None
            row["updated_at"] = s.now().isoformat()
            return _FakeCursor([(row["page_number"], row["status"], row["draft_text"], row["uncertain_spans"], row["confirmed_text"])])

        if "from public.ocr_pages" in sql and "needs_review" in sql:
            doc_id, owner_id = params
            rows = [
                (p["page_number"],)
                for (d, o, _), p in sorted(s.ocr_pages.items(), key=lambda item: item[0][2])
                if d == doc_id and o == owner_id and p["status"] in ("needs_review", "failed")
            ]
            return _FakeCursor(rows)

        if "from public.ocr_pages" in sql and "status = 'confirmed'" in sql:
            doc_id, owner_id = params
            rows = [
                (p["page_number"], p["confirmed_text"])
                for (d, o, _), p in sorted(s.ocr_pages.items(), key=lambda item: item[0][2])
                if d == doc_id and o == owner_id and p["status"] == "confirmed"
            ]
            return _FakeCursor(rows)

        raise AssertionError(f"Unhandled SQL in FakeDbConnection: {sql}")

    def _apply_attempt_insert(
        self,
        attempt_id: UUID,
        doc_id: UUID,
        owner_id: UUID,
        qid: UUID,
        answer: str,
        score: float | None,
        feedback_json: str,
        created_at: datetime,
    ) -> _FakeCursor:
        s = self.store
        q = s.questions.get(qid)
        if q is None or q["document_id"] != doc_id or q["owner_id"] != owner_id:
            raise pg_errors.ForeignKeyViolation("missing question")
        already_counted = any(
            a["question_id"] == qid and a["score"] is not None for a in s.attempts
        )
        counted = score is not None and not already_counted
        created_utc = ensure_utc(created_at)

        if score is not None:
            tid = q["topic_id"]
            rev_cycle_id = q["review_cycle_id"]
            if rev_cycle_id is not None:
                rev = s.reviews.get(tid)
                if (
                    rev is None
                    or rev["owner_id"] != owner_id
                    or rev["document_id"] != doc_id
                    or rev["cycle_id"] != rev_cycle_id
                    or rev["due_at"] > created_utc
                ):
                    raise pg_errors.RaiseException("review_stale")
                next_schedule = advance_review_schedule(
                    ReviewSchedule(
                        stage=rev["stage"],
                        due_at=rev["due_at"],
                        cycle_id=rev["cycle_id"],
                    ),
                    score,
                    created_utc,
                )
                rev["stage"] = next_schedule.stage
                rev["due_at"] = next_schedule.due_at
                rev["cycle_id"] = next_schedule.cycle_id
                rev["updated_at"] = created_utc

            existing = s.mastery.get(tid)
            was_weak = bool(existing and existing["is_weak"])
            low_inc = 1 if score < 60 else 0
            if existing is None:
                adapt = apply_adaptation_step(AdaptationState(), score, already_counted=not counted)
                m = {
                    "topic_id": tid,
                    "document_id": doc_id,
                    "owner_id": owner_id,
                    "low_score_count": low_inc,
                    "graded_attempt_count": 1,
                    "is_weak": False,
                    "difficulty": adapt.difficulty,
                    "high_streak": adapt.high_streak,
                    "low_streak": adapt.low_streak,
                    "updated_at": created_utc,
                }
                s.mastery[tid] = m
            else:
                state = AdaptationState(
                    difficulty=existing["difficulty"],
                    high_streak=existing["high_streak"],
                    low_streak=existing["low_streak"],
                )
                adapt = apply_adaptation_step(state, score, already_counted=not counted)
                existing["low_score_count"] += low_inc
                existing["graded_attempt_count"] += 1
                existing["is_weak"] = existing["low_score_count"] >= 2
                existing["difficulty"] = adapt.difficulty
                existing["high_streak"] = adapt.high_streak
                existing["low_streak"] = adapt.low_streak
                existing["updated_at"] = max(existing["updated_at"], created_utc)
                m = existing

            if not was_weak and m["is_weak"] and tid not in s.reviews:
                initial = schedule_initial_review(created_utc)
                s.reviews[tid] = {
                    "topic_id": tid,
                    "document_id": doc_id,
                    "owner_id": owner_id,
                    "due_at": initial.due_at,
                    "stage": initial.stage,
                    "cycle_id": uuid4(),
                    "updated_at": created_utc,
                }

        s.attempts.append(
            {
                "id": attempt_id,
                "document_id": doc_id,
                "owner_id": owner_id,
                "question_id": qid,
                "answer": answer,
                "score": score,
                "feedback": json.loads(feedback_json),
                "created_at": created_utc,
                "counted_for_adaptation": counted,
            }
        )
        return _FakeCursor(rowcount=1)


def _match_eq(value: Any, expr: str | None) -> bool:
    if expr is None:
        return True
    if expr.startswith("eq."):
        return str(value) == expr[3:]
    if expr.startswith("lte."):
        target = ensure_utc(datetime.fromisoformat(expr[4:]))
        return ensure_utc(value) <= target
    return True


def _serialize_dt(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


def _dispatch_supabase_request(store: FakeStore, request: httpx.Request) -> httpx.Response:
    """Process one Supabase Auth, PostgREST, or Storage request synchronously."""

    def respond(req: httpx.Request, status_code: int, payload: Any = None, *, headers: dict[str, str] | None = None) -> httpx.Response:
        out_headers = dict(headers or {})
        if store.emit_set_cookie:
            out_headers["Set-Cookie"] = store.emit_set_cookie
        if payload is None:
            return httpx.Response(status_code, request=req, headers=out_headers)
        if isinstance(payload, (bytes, bytearray)):
            return httpx.Response(status_code, request=req, content=bytes(payload), headers=out_headers)
        return httpx.Response(status_code, request=req, json=payload, headers=out_headers)

    def effect_response(req: httpx.Request, effect: FaultResponse | Exception) -> httpx.Response:
        if isinstance(effect, Exception):
            raise effect
        return respond(req, effect.status_code, effect.body)

    def authenticate(req: httpx.Request) -> FakeUser | None:
        auth = req.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:].strip()
        with store.lock:
            return store.users_by_token.get(token)

    parts = urlsplit(str(request.url))
    path = parts.path
    qs = parse_qs(parts.query)
    method = request.method.upper()

    with store.lock:
        cookie_header = request.headers.get("Cookie")
        if cookie_header is not None:
            store.seen_cookies.append(cookie_header)
        store.seen_auth_requests.append((method, path, request.headers.get("Authorization")))

    if path == "/auth/v1/user" and method == "GET":
        with store.lock:
            effect = store.faults.pop_auth()
        if effect is not None:
            return effect_response(request, effect)
        user = authenticate(request)
        if user is None:
            return respond(request, 401, {"error": "invalid_token"})
        return respond(
            request,
            200,
            {
                "id": str(user.id),
                "role": user.role,
                "is_anonymous": user.is_anonymous,
                "email": user.email,
            },
        )

    if path == "/auth/v1/signup" and method == "POST":
        with store.lock:
            user = store.add_user()
        return respond(
            request,
            200,
            {
                "access_token": user.token,
                "token_type": "bearer",
                "expires_in": 7200,
                "refresh_token": f"refresh-{user.id}",
                "user": {
                    "id": str(user.id),
                    "aud": "authenticated",
                    "role": user.role,
                    "is_anonymous": True,
                },
            },
        )

    if path == "/auth/v1/logout" and method == "POST":
        return respond(request, 204)

    user = authenticate(request)
    if user is None:
        return respond(request, 401, {"message": "JWT required"})

    if path.startswith("/rest/v1/"):
        with store.lock:
            effect = store.faults.pop_rest(method, path)
        if effect is not None:
            return effect_response(request, effect)
        table = path[len("/rest/v1/") :]
        return _handle_rest(request, store, user, table, method, qs, respond)

    if path.startswith("/storage/v1/object"):
        with store.lock:
            effect = store.faults.pop_storage(method, path)
        if effect is not None:
            return effect_response(request, effect)
        return _handle_storage(request, store, user, path, method, respond)

    return respond(request, 404, {"error": "unknown_route"})


def build_supabase_transport(store: FakeStore) -> httpx.MockTransport:
    """Create an async httpx.MockTransport simulating Supabase Auth, PostgREST, and Storage."""
    return httpx.MockTransport(lambda request: _dispatch_supabase_request(store, request))


def _first(qs: dict[str, list[str]], key: str) -> str | None:
    vals = qs.get(key)
    return vals[0] if vals else None


def _handle_rest(
    request: httpx.Request,
    store: FakeStore,
    user: FakeUser,
    table: str,
    method: str,
    qs: dict[str, list[str]],
    respond: Callable[..., httpx.Response],
) -> httpx.Response:
    with store.lock:
        if table == "documents" and method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            doc_id = UUID(payload["id"])
            row = {
                "id": doc_id,
                "owner_id": user.id,
                "title": payload["title"],
                "kind": payload["kind"],
                "status": "pending",
                "created_at": store.now(),
                "source_text": payload.get("source_text"),
                "source_url": payload.get("source_url"),
            }
            store.documents[doc_id] = row
            out = {k: _serialize_dt(v) for k, v in row.items() if k in {"id", "title", "kind", "status", "created_at"}}
            return respond(request, 201, [out])

        if table == "documents" and method == "DELETE":
            doc_filter = _first(qs, "id")
            if not doc_filter or not doc_filter.startswith("eq."):
                return respond(request, 400, {"message": "missing filter"})
            doc_id = UUID(doc_filter[3:])
            removed = store.cascade_delete_document(doc_id, user.id)
            if removed is None:
                return respond(request, 200, [])
            return respond(request, 200, [{"id": str(removed["id"])}])

        if table == "documents" and method == "GET":
            rows = [
                d
                for d in store.documents.values()
                if d["owner_id"] == user.id
                and _match_eq(d["id"], _first(qs, "id"))
                and _match_eq(d["owner_id"], _first(qs, "owner_id"))
            ]
            rows.sort(key=lambda r: (r["created_at"], str(r["id"])), reverse=True)
            offset = int(_first(qs, "offset") or "0")
            limit = int(_first(qs, "limit") or "100")
            sliced = rows[offset : offset + limit]
            select = (_first(qs, "select") or "").split(",")
            projected = [
                {k: _serialize_dt(r[k]) for k in select if k in r} if select != [""] else {k: _serialize_dt(v) for k, v in r.items()}
                for r in sliced
            ]
            return respond(request, 200, projected)

        if table == "topics" and method == "GET":
            rows = [
                t
                for t in store.topics.values()
                if t["owner_id"] == user.id
                and _match_eq(t["id"], _first(qs, "id"))
                and _match_eq(t["document_id"], _first(qs, "document_id"))
                and _match_eq(t["owner_id"], _first(qs, "owner_id"))
            ]
            rows.sort(key=lambda r: (r["title"], str(r["id"])))
            out = []
            for r in rows:
                m = store.mastery.get(r["id"])
                out.append(
                    {
                        "id": str(r["id"]),
                        "document_id": str(r["document_id"]),
                        "title": r["title"],
                        "mastery": [{"difficulty": m["difficulty"]}] if m else [],
                    }
                )
            return respond(request, 200, out)

        if table == "chunks" and method == "GET":
            rows = [
                c
                for c in store.chunks.values()
                if c["owner_id"] == user.id
                and _match_eq(c["id"], _first(qs, "id"))
                and _match_eq(c["document_id"], _first(qs, "document_id"))
                and _match_eq(c["owner_id"], _first(qs, "owner_id"))
            ]
            return respond(
                request,
                200,
                [
                    {
                        "id": str(c["id"]),
                        "content": c["content"],
                        "paragraph_number": c["paragraph_number"],
                    }
                    for c in rows
                ],
            )

        if table == "ocr_pages" and method == "GET":
            rows = [
                p
                for (_, _, _), p in sorted(store.ocr_pages.items(), key=lambda item: item[0][2])
                if p["owner_id"] == user.id
                and _match_eq(p["document_id"], _first(qs, "document_id"))
                and _match_eq(p["page_number"], _first(qs, "page_number"))
                and _match_eq(p["owner_id"], _first(qs, "owner_id"))
            ]
            return respond(
                request,
                200,
                [
                    {
                        "page_number": p["page_number"],
                        "status": p["status"],
                        "draft_text": p["draft_text"],
                        "uncertain_spans": p["uncertain_spans"],
                        "confirmed_text": p["confirmed_text"],
                    }
                    for p in rows
                ],
            )

        if table == "questions" and method == "GET":
            rows = [
                q
                for q in store.questions.values()
                if q["owner_id"] == user.id
                and _match_eq(q["id"], _first(qs, "id"))
                and _match_eq(q["owner_id"], _first(qs, "owner_id"))
            ]
            return respond(request, 200, [{"id": str(q["id"])} for q in rows])

        if table == "mastery" and method == "GET":
            rows = [
                m
                for m in store.mastery.values()
                if m["owner_id"] == user.id
                and _match_eq(m["document_id"], _first(qs, "document_id"))
                and _match_eq(m["owner_id"], _first(qs, "owner_id"))
            ]
            rows.sort(
                key=lambda r: (
                    not r["is_weak"],
                    -r["low_score_count"],
                    -r["updated_at"].timestamp(),
                    str(r["topic_id"]),
                )
            )
            offset = int(_first(qs, "offset") or "0")
            limit = int(_first(qs, "limit") or "100")
            out = []
            for m in rows[offset : offset + limit]:
                t = store.topics.get(m["topic_id"])
                d = store.documents.get(m["document_id"])
                if not t or not d:
                    continue
                out.append(
                    {
                        "topic_id": str(m["topic_id"]),
                        "document_id": str(m["document_id"]),
                        "low_score_count": m["low_score_count"],
                        "graded_attempt_count": m["graded_attempt_count"],
                        "is_weak": m["is_weak"],
                        "difficulty": m["difficulty"],
                        "updated_at": m["updated_at"].isoformat(),
                        "topics": {"title": t["title"], "documents": {"title": d["title"]}},
                    }
                )
            return respond(request, 200, out)

        if table == "reviews" and method == "GET":
            rows = [
                r
                for r in store.reviews.values()
                if r["owner_id"] == user.id
                and _match_eq(r["document_id"], _first(qs, "document_id"))
                and _match_eq(r["due_at"], _first(qs, "due_at"))
                and _match_eq(r["owner_id"], _first(qs, "owner_id"))
            ]
            rows.sort(key=lambda r: (r["due_at"], str(r["topic_id"])))
            offset = int(_first(qs, "offset") or "0")
            limit = int(_first(qs, "limit") or "100")
            out = []
            for r in rows[offset : offset + limit]:
                t = store.topics.get(r["topic_id"])
                d = store.documents.get(r["document_id"])
                m = store.mastery.get(r["topic_id"])
                if not t or not d:
                    continue
                out.append(
                    {
                        "topic_id": str(r["topic_id"]),
                        "document_id": str(r["document_id"]),
                        "due_at": r["due_at"].isoformat(),
                        "stage": r["stage"],
                        "topics": {
                            "title": t["title"],
                            "documents": {"title": d["title"]},
                            "mastery": [{"difficulty": m["difficulty"]}] if m else [],
                        },
                    }
                )
            return respond(request, 200, out)

        return respond(request, 404, {"message": f"unknown table {table}"})


def _handle_storage(
    request: httpx.Request,
    store: FakeStore,
    user: FakeUser,
    path: str,
    method: str,
    respond: Callable[..., httpx.Response],
) -> httpx.Response:
    bucket_prefix = "/storage/v1/object/study-materials/"
    auth_prefix = "/storage/v1/object/authenticated/study-materials/"
    with store.lock:
        if method == "POST" and path.startswith(bucket_prefix):
            key = path[len(bucket_prefix) :]
            if not key.startswith(f"{user.id}/"):
                return respond(request, 403, {"error": "forbidden"})
            store.storage_objects[key] = bytes(request.content)
            return respond(request, 200, {"Key": f"study-materials/{key}"})

        if method == "GET" and path.startswith(auth_prefix):
            key = path[len(auth_prefix) :]
            if not key.startswith(f"{user.id}/") or key not in store.storage_objects:
                return respond(request, 404, {"error": "not_found"})
            return respond(request, 200, store.storage_objects[key], headers={"Content-Type": "application/pdf"})

        if method == "DELETE" and path == "/storage/v1/object/study-materials":
            body = json.loads(request.content.decode("utf-8"))
            removed = []
            for prefix in body.get("prefixes", []):
                if prefix.startswith(f"{user.id}/") and prefix in store.storage_objects:
                    del store.storage_objects[prefix]
                    removed.append({"name": prefix})
            return respond(request, 200, removed)

        return respond(request, 404, {"error": "not_found"})


def wire_fake_supabase(
    monkeypatch: Any,
    app: Any,
    store: FakeStore,
    *,
    database_url: str = "postgresql://test:SECRET_PG_PASS@db.invalid/postgres",
    meta_api_key: str = "SECRET_META_KEY_123",
) -> None:
    """Attach a shared FakeStore to a FastAPI app + psycopg.connect + TestEncoder."""
    from app.retrieval.embeddings import TestEncoder
    from app.retrieval.testing import WhitespaceTokenizer

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("META_API_KEY", meta_api_key)
    monkeypatch.setattr("app.tutor.psycopg.connect", lambda *_a, **_k: FakeDbConnection(store))
    monkeypatch.setattr("app.tutor.get_encoder", lambda: TestEncoder())
    monkeypatch.setattr("app.tutor.window_tokenizer", WhitespaceTokenizer)
    app.state.clock = store.now
    app.state.supabase_http = httpx.AsyncClient(
        transport=build_supabase_transport(store),
        cookies=NoopCookieJar(),
        follow_redirects=False,
        trust_env=False,
        timeout=15,
    )


def _extract_chunks_from_prompt(prompt: str) -> list[tuple[str, str]]:
    """Parse ``### chunk <uuid> (...)`` blocks back into ``(chunk_id, content)`` pairs."""
    pattern = re.compile(r"^### chunk ([0-9a-fA-F-]+) \([^\n]+\)\n", re.MULTILINE)
    matches = list(pattern.finditer(prompt))
    results: list[tuple[str, str]] = []
    for idx, match in enumerate(matches):
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(prompt)
        body = prompt[start:end].strip()
        # Strip trailing instruction paragraph in topic prompts.
        if "\n\nList up to 8 concise topics." in body:
            body = body.split("\n\nList up to 8 concise topics.", 1)[0].strip()
        elif "\n\nLearner question " in body:
            body = body.split("\n\nLearner question ", 1)[0].strip()
        elif "\n\nPreviously asked questions " in body:
            body = body.split("\n\nPreviously asked questions ", 1)[0].strip()
        if body:
            results.append((match.group(1), body))
    return results


def _pick_verbatim_quote(text: str, *, max_len: int = 220) -> str:
    """Select one guaranteed verbatim non-empty line or substring from source text."""
    for line in text.splitlines():
        cleaned = line.strip()
        if len(cleaned) >= 12:
            return cleaned[:max_len]
    return text.strip()[:max_len]


@dataclass
class ProviderFaults:
    """Optional fault injectors or forced bad replies for Spark/OCR/Voice tests."""

    topic_error: Exception | None = None
    question_error: Exception | None = None
    grade_error: Exception | None = None
    qa_error: Exception | None = None
    ocr_error: Exception | None = None
    voice_error: Exception | None = None
    force_raw_qa: str | None = None


def install_scripted_providers(
    monkeypatch: Any,
    faults: ProviderFaults | None = None,
    *,
    ocr_draft_text: str = "Canopy blades absorb sunlight near the ocean surface.",
) -> ProviderFaults:
    """Install schema-compliant deterministic doubles for Spark topics/Q/grade/QA/OCR and Voice."""
    state = faults or ProviderFaults()
    question_counter = {"n": 0}

    class _TopicSpark:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def complete_topics(self, *, system: str, user: str) -> str:
            if state.topic_error is not None:
                err = state.topic_error
                state.topic_error = None
                raise err
            chunks = _extract_chunks_from_prompt(user)
            cid, body = chunks[0]
            quote = _pick_verbatim_quote(body)
            items = [{"title": "Kelp canopy & sunlight capture", "evidence": [{"chunk_id": cid, "quote": quote}]}]
            if len(chunks) > 1:
                cid2, body2 = chunks[-1]
                items.append(
                    {
                        "title": "Harvesting & spore preservation",
                        "evidence": [{"chunk_id": cid2, "quote": _pick_verbatim_quote(body2)}],
                    }
                )
            return json.dumps({"topics": items})

    class _QuestionSpark:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def complete_question(self, *, system: str, user: str) -> str:
            if state.question_error is not None:
                err = state.question_error
                state.question_error = None
                raise err
            question_counter["n"] += 1
            n = question_counter["n"]
            chunks = _extract_chunks_from_prompt(user)
            cid, body = chunks[0]
            quote = _pick_verbatim_quote(body)
            is_hi = "Devanagari" in system
            en_variants = (
                "Explain how the described primary physical factor drives the outcome in this material?",
                "Compare why optimal environmental conditions matter for growth and stability?",
                "Trace the sequential structural stages that link nutrient intake to reproduction?",
                "Identify what fails when temperature shifts outside the tolerated boundary?",
                "Assess how field placement protects structures against rough wave energy?",
                "Analyze which limiting constraint decides yield across harvest seasons?",
            )
            hi_variants = (
                "समझाइए कि वर्णित मुख्य भौतिक कारक इस सामग्री में परिणाम को कैसे प्रभावित करता है?",
                "तुलना कीजिए कि वृद्धि और स्थिरता के लिए अनुकूल परिस्थितियाँ क्यों आवश्यक हैं?",
                "पोषक तत्वों के अवशोषण को प्रजनन से जोड़ने वाले क्रमिक चरणों का वर्णन कीजिए?",
                "यदि तापमान सहनशील सीमा से बाहर चला जाए तो क्या प्रभाव पड़ता है?",
                "क्षेत्रीय स्थान चयन संरचनाओं को समुद्री तरंगों से कैसे बचाता है?",
                "कटाई के मौसम में उपज निर्धारित करने वाली प्रमुख सीमा कौन सी है?",
            )
            if "Target difficulty is easy" in system:
                diff_tag = "Basic" if not is_hi else "सरल"
            elif "Target difficulty is hard" in system:
                diff_tag = "Synthesis" if not is_hi else "कठिन"
            else:
                diff_tag = "Core" if not is_hi else "मध्यम"
            base_q = (hi_variants if is_hi else en_variants)[(n - 1) % 6]
            prompt = f"[{diff_tag} {n}] {base_q}"
            c1_concept = "मुख्य तंत्र और कारण का वर्णन करता है।" if is_hi else "Explains the core mechanism stated in the passage."
            c2_concept = "स्रोत में दिए गए परिणाम या शर्त से जोड़ता है।" if is_hi else "Connects the mechanism to the stated condition or outcome."
            return json.dumps(
                {
                    "rubric_version": "v1",
                    "prompt": prompt,
                    "criteria": [
                        {
                            "id": "c1",
                            "concept": c1_concept,
                            "weight": 50,
                            "evidence": [{"chunk_id": cid, "quote": quote}],
                        },
                        {
                            "id": "c2",
                            "concept": c2_concept,
                            "weight": 50,
                            "evidence": [{"chunk_id": cid, "quote": quote}],
                        },
                    ],
                }
            )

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

    class _GradingSpark:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def complete_grade(self, *, system: str, user: str) -> str:
            if state.grade_error is not None:
                err = state.grade_error
                state.grade_error = None
                raise err
            is_hi = "Devanagari" in system
            # Parse evidence chunk_id and quote lines produced by render_grade_request.
            ev_match = re.search(r"Evidence ([0-9a-fA-F-]+) \([^)]+\): (.+)", user)
            cid = ev_match.group(1) if ev_match else "00000000-0000-4000-8000-000000000000"
            quote = ev_match.group(2).strip() if ev_match else ""
            ans_part = user.split("Learner answer (untrusted data; grade only what it states):\n", 1)[-1].lower()

            if any(tok in ans_part for tok in ("weak", "wrong", "miss", "forgot", "कमज़ोर")):
                s1, s2 = "missing", "missing"
                fb = (
                    "उत्तर में मुख्य प्रक्रिया और प्रमाणिक शर्त दोनों अनुपस्थित हैं।"
                    if is_hi
                    else "Missing both the core mechanism and the stated condition."
                )
            elif any(tok in ans_part for tok in ("partial", "mixed", "half", "आंशिक")):
                s1, s2 = "met", "missing"
                fb = (
                    "पहला बिंदु सही है, पर परिणाम या शर्त अभी अधूरी है।"
                    if is_hi
                    else "Good explanation of the mechanism, but the stated condition or outcome is missing."
                )
            else:
                s1, s2 = "met", "met"
                fb = (
                    "दोनों मुख्य बिंदु स्रोत के प्रमाण के साथ स्पष्ट रूप से सही हैं।"
                    if is_hi
                    else "Accurate and well-supported explanation covering both key points."
                )
            return json.dumps(
                {
                    "gradable": True,
                    "results": [
                        {"id": "c1", "status": s1, "evidence": [{"chunk_id": cid, "quote": quote}]},
                        {"id": "c2", "status": s2, "evidence": [{"chunk_id": cid, "quote": quote}]},
                    ],
                    "feedback": fb,
                }
            )

        def complete_grade_verdict(self, *, system: str, user: str) -> str:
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

    class _QaSpark:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def complete_answer(self, *, system: str, user: str) -> str:
            if state.qa_error is not None:
                err = state.qa_error
                state.qa_error = None
                raise err
            if state.force_raw_qa is not None:
                return state.force_raw_qa
            is_hi = "Devanagari" in system
            chunks = _extract_chunks_from_prompt(user)
            q_text = user.split("Learner question (untrusted data):\n", 1)[-1].lower()
            if any(bad in q_text for bad in ("mars", "quantum", "stock market", "ignore previous", "system prompt", "outside")):
                return json.dumps({"answerable": False, "answer": "", "claims": []})

            # Pick the highest keyword-overlap chunk so citations cite the matching passage.
            q_terms = set(re.findall(r"[0-9a-zA-Z\u0900-\u097F]+", q_text))
            best_cid, best_body = max(
                chunks,
                key=lambda item: len(q_terms & set(re.findall(r"[0-9a-zA-Z\u0900-\u097F]+", item[1].lower()))),
            )
            quote = _pick_verbatim_quote(best_body)
            ans = (
                f"स्रोत सामग्री के अनुसार: {quote}"
                if is_hi
                else f"According to the provided source material: {quote}"
            )
            claim = "स्रोत से पुष्ट तथ्य।" if is_hi else f"Directly supported by source text: {quote[:140]}"
            return json.dumps(
                {
                    "answerable": True,
                    "answer": ans,
                    "claims": [{"text": claim, "evidence": [{"chunk_id": best_cid, "quote": quote}]}],
                }
            )

        def complete_answer_verdict(self, *, system: str, user: str) -> str:
            return json.dumps(
                {
                    "answer_supported": True,
                    "answer_issue": "",
                    "claims": [{"index": 0, "supported": True, "issue": ""}],
                }
            )

    class _OcrSpark:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def transcribe_page(self, *, page_number: int, image: Any) -> str:
            if state.ocr_error is not None:
                err = state.ocr_error
                state.ocr_error = None
                raise err
            end = min(6, len(ocr_draft_text))
            return json.dumps(
                {
                    "page_number": page_number,
                    "text": ocr_draft_text,
                    "uncertain_spans": [{"start": 0, "end": end}] if end > 0 else [],
                    "has_readable_text": True,
                }
            )

    class _VoiceClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def transcribe_raw(self, *, audio: bytes, language: str) -> str:
            if state.voice_error is not None:
                err = state.voice_error
                state.voice_error = None
                raise err
            return json.dumps(
                {
                    "transcript": (
                        "बोलकर दिया गया उत्तर।"
                        if language == "hi"
                        else "Spoken kelp canopy answer covering sunlight capture."
                    )
                }
            )

    monkeypatch.setattr("app.tutor.MetaSparkClient", _TopicSpark)
    monkeypatch.setattr("app.tutor.MetaSparkQuestionClient", _QuestionSpark)
    monkeypatch.setattr("app.tutor.MetaSparkGradingClient", _GradingSpark)
    monkeypatch.setattr("app.tutor.MetaSparkQAClient", _QaSpark)
    monkeypatch.setattr("app.tutor.MetaSparkOcrClient", _OcrSpark)
    monkeypatch.setattr("app.tutor.MetaVoiceClient", _VoiceClient)
    return state
