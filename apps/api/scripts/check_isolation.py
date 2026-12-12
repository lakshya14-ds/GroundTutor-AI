"""Run the hosted isolation gate with two disposable anonymous learners."""

import asyncio
from base64 import b64encode
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
from dotenv import dotenv_values
from psycopg import sql

from app.config import Settings
from app.main import create_app

BUCKET = "study-materials"


def require(response: httpx.Response, expected: int, label: str) -> httpx.Response:
    if response.status_code != expected:
        raise AssertionError(f"{label}: expected HTTP {expected}, got {response.status_code}")
    return response


def pdf_fixture() -> bytes:
    body = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate((
        b"<</Type /Catalog /Pages 2 0 R>>",
        b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 100 100]>>",
    ), 1):
        offsets.append(len(body))
        body.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(body)
    body.extend(b"xref\n0 4\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        body.extend(f"{offset:010d} 00000 n \n".encode())
    body.extend(f"trailer\n<</Size 4 /Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(body)


async def seed(db, user: str, document: str) -> dict[str, str]:
    topic, question, chunk, attempt = (str(uuid4()) for _ in range(4))
    await db.execute(
        "insert into public.topics(id,document_id,owner_id,title) values (%s,%s,%s,'Isolation topic')",
        (topic, document, user),
    )
    await db.execute(
        """insert into public.chunks(id,document_id,owner_id,ordinal,page_number,content,embedding)
           values (%s,%s,%s,0,1,'Isolation chunk',array_fill(0::real, array[384])::extensions.vector)""",
        (chunk, document, user),
    )
    await db.execute(
        "insert into public.topic_evidence(topic_id,chunk_id,document_id,owner_id) values (%s,%s,%s,%s)",
        (topic, chunk, document, user),
    )
    await db.execute(
        """insert into public.questions(id,document_id,owner_id,topic_id,kind,language,prompt)
           values (%s,%s,%s,%s,'causal','en','Isolation question')""",
        (question, document, user, topic),
    )
    await db.execute(
        """insert into private.question_rubrics(question_id,rubric)
           values (%s, jsonb_build_object('fixture', true))""",
        (question,),
    )
    await db.execute(
        """insert into public.attempts(id,document_id,owner_id,question_id,answer,score)
           values (%s,%s,%s,%s,'Isolation answer',50)""",
        (attempt, document, user, question),
    )
    await db.execute(
        "insert into public.reviews(topic_id,document_id,owner_id,due_at) values (%s,%s,%s,now())",
        (topic, document, user),
    )
    await db.commit()
    return {"topics": topic, "chunks": chunk, "questions": question, "attempts": attempt, "mastery": topic, "reviews": topic}


async def create_user(project: httpx.AsyncClient) -> tuple[str, dict]:
    response = await project.post("/auth/v1/signup", json={})
    session = require(response, 200, "anonymous signup").json()
    user = session["user"]
    assert user["is_anonymous"] is True, "signup did not produce an anonymous learner"
    return user["id"], {"Authorization": "Bearer " + session["access_token"]}


async def check_text_and_url(api, auth):
    for fixture in (
        {"title": "Isolation notes", "kind": "text", "text": "Synthetic study notes."},
        {"title": "Isolation URL", "kind": "url", "url": "https://example.org/study"},
    ):
        response = await api.post("/documents", headers=auth, json=fixture)
        document = require(response, 201, f"create {fixture['kind']}").json()
        assert document["kind"] == fixture["kind"] and document["status"] == "pending"
        require(await api.delete("/documents/" + document["id"], headers=auth), 204, "fixture source delete")


async def check_pair(api, project, owner, peer, pdf):
    owner_id, owner_auth, doc_id, ids = owner
    peer_id, peer_auth, other_doc, _ = peer
    doc_path = f"/documents/{doc_id}"
    object_name = f"{owner_id}/{doc_id}/source.pdf"
    storage_path = f"/storage/v1/object/authenticated/{BUCKET}/{object_name}"

    listed = require(await api.get("/documents", headers=owner_auth), 200, "owner list").json()
    assert {document["id"] for document in listed} == {doc_id}
    require(await api.get(doc_path, headers=owner_auth), 200, "owner read")
    own_pdf = require(await api.get(f"{doc_path}/pdf", headers=owner_auth), 200, "owner PDF through API")
    assert own_pdf.content == pdf and own_pdf.headers["cache-control"] == "private, no-store"
    own_passage = require(
        await api.get(f"{doc_path}/chunks/{ids['chunks']}", headers=owner_auth), 200, "owner citation through API"
    )
    assert own_passage.json()["content"] == "Isolation chunk"
    require(await api.get(doc_path, headers=peer_auth), 404, "peer read")
    require(await api.delete(doc_path, headers=peer_auth), 404, "peer delete")
    require(await api.get(f"{doc_path}/topics", headers=peer_auth), 404, "peer topics")
    topics = require(await api.get(f"{doc_path}/topics", headers=owner_auth), 200, "owner topics").json()
    assert [row["id"] for row in topics] == [ids["topics"]]
    for table in ("mastery", "reviews"):
        rows = require(await api.get(f"/{table}", headers=owner_auth), 200, table).json()
        assert [row["document_id"] for row in rows] == [doc_id]

    question = {"document_id": doc_id, "topic_id": ids["topics"], "kind": "causal"}
    require(await api.post("/questions", headers=owner_auth, json=question), 409, "pending source cannot generate")
    require(await api.post("/questions", headers=peer_auth, json=question), 404, "peer question contract")
    require(await api.post(f"{doc_path}/prepare", headers=peer_auth), 404, "peer prepare")
    require(await api.get(f"{doc_path}/pdf", headers=peer_auth), 404, "peer PDF through API")
    require(
        await api.get(f"{doc_path}/chunks/{ids['chunks']}", headers=peer_auth), 404, "peer citation through API"
    )
    attempt = {"question_id": ids["questions"], "answer": "Isolation answer"}
    require(await api.post("/attempts", headers=peer_auth, json=attempt), 404, "peer attempt contract")

    for table in ("documents", *ids):
        key = "id" if table == "documents" else "document_id"
        params = {key: f"eq.{doc_id}", "select": key}
        own_rows = require(
            await project.get(f"/rest/v1/{table}", headers=owner_auth, params=params), 200, f"owner {table}"
        ).json()
        assert own_rows == [{key: doc_id}], f"owner could not read fixture {table}"
        hidden = require(
            await project.get(f"/rest/v1/{table}", headers=peer_auth, params=params), 200, f"peer {table}"
        ).json()
        assert hidden == [], f"peer could read {table}"

    peer_attempt = await project.delete(
        "/rest/v1/documents", params={"id": f"eq.{doc_id}"},
        headers={**peer_auth, "Prefer": "return=representation"},
    )
    assert require(peer_attempt, 200, "peer direct delete").json() == []

    forged_owner = await project.post(
        "/rest/v1/documents", headers=owner_auth,
        json={"owner_id": peer_id, "kind": "text", "title": "Ownership fixture", "source_text": "Synthetic"},
    )
    assert forged_owner.status_code == 403, "a learner assigned a source to another learner"

    own_pdf = require(await project.get(storage_path, headers=owner_auth), 200, "owner download")
    assert own_pdf.content == pdf
    hidden_pdf = await project.get(storage_path, headers=peer_auth)
    assert hidden_pdf.status_code in {400, 401, 403, 404}, "peer downloaded a private PDF"
    public_pdf = await project.get(f"/storage/v1/object/public/{BUCKET}/{object_name}")
    assert public_pdf.status_code in {400, 401, 403, 404}, "public request downloaded a private PDF"

    peer_put = await project.post(
        f"/storage/v1/object/{BUCKET}/{owner_id}/{other_doc}/source.pdf",
        headers={**peer_auth, "Content-Type": "application/pdf"}, content=pdf,
    )
    assert peer_put.status_code in {400, 401, 403, 404}, "peer wrote into another learner's folder"
    peer_remove = await project.request(
        "DELETE", f"/storage/v1/object/{BUCKET}",
        headers=peer_auth, json={"prefixes": [object_name]},
    )
    if peer_remove.status_code == 200:
        assert peer_remove.json() == [], "peer removed a private PDF"
    else:
        assert peer_remove.status_code in {400, 401, 403, 404}, "unexpected peer Storage delete status"
    require(await project.get(storage_path, headers=owner_auth), 200, "owner download after peer delete")


async def check_mastery(api, db, owner, peer):
    owner_id, owner_auth, doc_id, ids = owner
    path = f"/mastery?document_id={doc_id}"
    require(await api.get(path, headers=peer[1]), 404, "peer scoped mastery")

    async def check_counts(low, graded, weak):
        (row,) = require(await api.get(path, headers=owner_auth), 200, "owner scoped mastery").json()
        assert row["topic_title"] == "Isolation topic" and row["document_title"] == "Disposable GroundTutor isolation PDF"
        assert (row["low_score_count"], row["graded_attempt_count"], row["is_weak"]) == (low, graded, weak)

    await check_counts(1, 1, False)
    for score, expected in ((None, (1, 1, False)), (60, (1, 2, False)), (0, (2, 3, True)), (100, (2, 4, True))):
        await db.execute(
            """insert into public.attempts(document_id,owner_id,question_id,answer,score)
               values (%s,%s,%s,'Mastery fixture',%s)""",
            (doc_id, owner_id, ids["questions"], score),
        )
        await db.commit()
        await check_counts(*expected)


async def main():
    repo = Path(__file__).resolve().parents[3]
    env = dotenv_values(repo / ".env", encoding="utf-8-sig")
    settings = Settings.from_env()
    assert settings.supabase_url and settings.supabase_publishable_key and env.get("DATABASE_URL"), (
        "SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY and DATABASE_URL are required in the ignored .env"
    )
    api_transport = httpx.ASGITransport(app=create_app(settings))
    async with (
        httpx.AsyncClient(transport=api_transport, base_url="http://test", timeout=20) as api,
        httpx.AsyncClient(
            base_url=settings.supabase_url, headers={"apikey": settings.supabase_publishable_key}, timeout=20
        ) as project,
        await psycopg.AsyncConnection.connect(env["DATABASE_URL"], sslmode="require", connect_timeout=10) as db,
    ):
        users = []
        documents = []
        pdf = pdf_fixture()
        try:
            require(await api.get("/documents"), 401, "missing bearer")
            require(await api.get("/documents", headers={"Authorization": "Bearer invalid"}), 401, "invalid bearer")
            data = {"title": "Disposable GroundTutor isolation PDF", "kind": "pdf", "content_base64": b64encode(pdf).decode()}
            for _ in range(2):
                user, auth = await create_user(project)
                users.append(user)
                session = require(await api.get("/auth/session", headers=auth), 200, "verified session").json()
                assert session["id"] == user and session["is_anonymous"]
                document = require(await api.post("/documents", headers=auth, json=data), 201, "create PDF").json()
                assert document["status"] == "pending"
                doc_id = document["id"]
                documents.append((user, auth, doc_id))
            assert len(set(users)) == 2

            first, second = [(*entry, await seed(db, entry[0], entry[2])) for entry in documents]
            for owner, peer in ((first, second), (second, first)):
                await check_pair(api, project, owner, peer, pdf)
            await check_mastery(api, db, first, second)
            await check_text_and_url(api, first[1])
            schema_privilege = await db.execute("select has_schema_privilege('authenticated', 'private', 'USAGE')")
            assert await schema_privilege.fetchone() == (False,), "authenticated can inspect the private rubric schema"
            for _, auth, doc_id in documents:
                require(await api.delete(f"/documents/{doc_id}", headers=auth), 204, "owner delete")
                require(await api.get(f"/documents/{doc_id}", headers=auth), 404, "deleted document")
                assert require(await api.get("/mastery", headers=auth), 200, "mastery after source deletion").json() == []
            for relation in ("documents", "chunks", "topics", "topic_evidence", "questions", "attempts", "mastery", "reviews"):
                remaining = await db.execute(
                    sql.SQL("select count(*) from public.{} where owner_id = any(%s::uuid[])").format(sql.Identifier(relation)),
                    (users,),
                )
                assert await remaining.fetchone() == (0,), f"{relation} survived source deletion"
            remaining = await db.execute(
                """select (select count(*) from storage.objects where bucket_id = %s
                           and (storage.foldername(name))[1] = any(%s)),
                          (select count(*) from private.question_rubrics where question_id = any(%s::uuid[]))""",
                (BUCKET, users, [first[3]["questions"], second[3]["questions"]]),
            )
            assert await remaining.fetchone() == (0, 0), "private PDFs or rubrics survived deletion"
        finally:
            await db.rollback()
            for user, auth, doc_id in documents:
                cleanup = await project.request(
                    "DELETE", f"/storage/v1/object/{BUCKET}", headers=auth,
                    json={"prefixes": [f"{user}/{doc_id}/source.pdf"]},
                )
                require(cleanup, 200, "fixture PDF cleanup")
            if users:
                await db.execute("delete from auth.users where id = any(%s::uuid[]) and is_anonymous", (users,))
                await db.commit()
    print("PASS: two live anonymous users, RLS, PDF and rubric privacy, mastery thresholds and cascading deletion.")


if __name__ == "__main__":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
