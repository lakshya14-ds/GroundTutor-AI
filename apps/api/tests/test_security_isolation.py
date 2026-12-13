"""Security matrix sections A & B: multi-learner isolation, pool safety, and deletion."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import wave
from uuid import UUID

import httpx
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.reviews import interval_for_stage
from app.supabase import NoopCookieJar
from tests.fake_supabase import (
    FakeStore,
    install_scripted_providers,
    wire_fake_supabase,
)


def _make_nonblank_png(label: str = "KELP NOTE") -> bytes:
    img = Image.new("RGB", (320, 180), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 300, 160), outline=(0, 0, 0), width=4)
    draw.text((24, 70), label, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_text_pdf(pages: list[str]) -> bytes:
    """Build a minimal deterministic text PDF with physical pages."""
    objects: list[bytes] = []
    page_ids: list[int] = []
    font_id = 3 + len(pages) * 2
    for idx, text in enumerate(pages):
        content_id = 3 + idx * 2
        page_id = content_id + 1
        page_ids.append(page_id)
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    all_objs: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode(),
        *objects,
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj_num, body in enumerate(all_objs, 1):
        offsets.append(len(out))
        out += f"{obj_num} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(all_objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Root 1 0 R /Size {len(all_objs) + 1} >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    return bytes(out)


def _make_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x00" * 1600)
    return buf.getvalue()


def _assert_no_private_fields(payload: object) -> None:
    serialized = json.dumps(payload)
    for forbidden in ('"rubric"', '"rubrics"', '"criteria"', '"review_cycle_id"', '"cycle_id"', '"owner_id"'):
        assert forbidden not in serialized, f"private field {forbidden} leaked in {serialized}"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_lifespan_pool_config_and_concurrent_cookie_bearer_isolation(monkeypatch):
    store = FakeStore()
    store.emit_set_cookie = "sb-session=poisoned-cookie; Path=/; HttpOnly"
    user_a = store.add_user(token="token-learner-A")
    user_b = store.add_user(token="token-learner-B")

    async def scenario():
        app = create_app(
            Settings(
                supabase_url="https://supabase.test",
                supabase_publishable_key="pub-key",
                cors_origins=("https://app.test",),
            )
        )
        async with app.router.lifespan_context(app):
            pool = app.state.supabase_http
            assert isinstance(pool.cookies.jar, NoopCookieJar)
            assert pool.follow_redirects is False
            assert pool.trust_env is False

            wire_fake_supabase(monkeypatch, app, store)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
                doc_a = (
                    await client.post(
                        "/documents",
                        headers=_auth(user_a.token),
                        json={"kind": "text", "title": "A Notes", "text": "Kelp absorbs light."},
                    )
                ).json()["id"]
                doc_b = (
                    await client.post(
                        "/documents",
                        headers=_auth(user_b.token),
                        json={"kind": "text", "title": "B Notes", "text": "Kelp absorbs light."},
                    )
                ).json()["id"]

                async def hit_a():
                    r = await client.get("/documents", headers=_auth(user_a.token))
                    assert r.status_code == 200
                    assert [d["id"] for d in r.json()] == [doc_a]

                async def hit_b():
                    r = await client.get("/documents", headers=_auth(user_b.token))
                    assert r.status_code == 200
                    assert [d["id"] for d in r.json()] == [doc_b]

                await asyncio.gather(*(hit_a() if idx % 2 == 0 else hit_b() for idx in range(16)))

        assert store.seen_cookies == []
        # Verify alternating bearers stayed strictly isolated per request.
        doc_reqs = [req for req in store.seen_auth_requests if req[1] == "/rest/v1/documents" and req[0] == "GET"]
        assert len(doc_reqs) == 16
        assert {req[2] for req in doc_reqs} == {f"Bearer {user_a.token}", f"Bearer {user_b.token}"}

    asyncio.run(scenario())


def test_unauthenticated_requests_denied_on_all_protected_routes(monkeypatch):
    store = FakeStore()
    anon_role_user = store.add_user(token="role-anon-jwt", role="anon")

    async def scenario():
        app = create_app(
            Settings(
                supabase_url="https://supabase.test",
                supabase_publishable_key="pub-key",
                rate_limit_enabled=False,
            )
        )
        wire_fake_supabase(monkeypatch, app, store)
        doc_id = "11111111-1111-4111-8111-111111111111"
        chunk_id = "22222222-2222-4222-8222-222222222222"
        protected = [
            ("GET", "/auth/session", None),
            ("GET", "/documents", None),
            ("POST", "/documents", {"kind": "text", "title": "T", "text": "X"}),
            ("GET", f"/documents/{doc_id}", None),
            ("DELETE", f"/documents/{doc_id}", None),
            ("POST", f"/documents/{doc_id}/prepare", None),
            ("GET", f"/documents/{doc_id}/topics", None),
            ("GET", f"/documents/{doc_id}/pdf", None),
            ("GET", f"/documents/{doc_id}/chunks/{chunk_id}", None),
            ("GET", f"/documents/{doc_id}/review", None),
            ("GET", f"/documents/{doc_id}/review/1/image", None),
            ("POST", f"/documents/{doc_id}/review/1/confirm", {"text": "ok"}),
            ("POST", f"/documents/{doc_id}/review/1/skip", None),
            ("POST", f"/documents/{doc_id}/review/1/retry", None),
            ("GET", "/mastery", None),
            ("GET", "/reviews", None),
            (
                "POST",
                "/questions",
                {"document_id": doc_id, "topic_id": chunk_id, "kind": "causal", "language": "en"},
            ),
            ("POST", "/attempts", {"question_id": doc_id, "answer": "a"}),
            ("POST", "/ask", {"document_id": doc_id, "question": "q", "language": "en"}),
            (
                "POST",
                "/transcribe",
                {"document_id": doc_id, "audio_base64": "eA==", "media_type": "audio/wav", "language": "en"},
            ),
        ]
        bad_headers = [
            {},
            {"Authorization": "Bearer "},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer invalid.jwt.token"},
            {"Authorization": f"Bearer {anon_role_user.token}"},
        ]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            for hdr in bad_headers:
                for method, path, body in protected:
                    res = await client.request(method, path, headers=hdr, json=body)
                    assert res.status_code == 401, f"{method} {path} with {hdr} gave {res.status_code}"
                    assert res.headers.get("www-authenticate") == "Bearer"

    asyncio.run(scenario())


def test_two_learners_identical_content_isolation_id_substitution_and_deletion(monkeypatch):
    quote = "Canopy blades absorb sunlight near the ocean surface."
    install_scripted_providers(monkeypatch, ocr_draft_text=quote)
    store = FakeStore()
    user_a = store.add_user()
    user_b = store.add_user()

    async def scenario():
        app = create_app(
            Settings(
                supabase_url="https://supabase.test",
                supabase_publishable_key="pub-key",
                rate_limit_enabled=False,
            )
        )
        wire_fake_supabase(monkeypatch, app, store)
        pdf_bytes = _make_text_pdf([quote])
        photo_b64 = base64.b64encode(_make_nonblank_png("KELP SCAN PAGE")).decode("ascii")
        wav_b64 = base64.b64encode(_make_wav()).decode("ascii")

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            # Both learners upload identical PDF text, plus A has a scan-review photo doc and B has a second doc.
            a_pdf_doc = (
                await client.post(
                    "/documents",
                    headers=_auth(user_a.token),
                    json={
                        "kind": "pdf",
                        "title": "Kelp Guide",
                        "content_base64": base64.b64encode(pdf_bytes).decode("ascii"),
                    },
                )
            ).json()["id"]
            a_scan_doc = (
                await client.post(
                    "/documents",
                    headers=_auth(user_a.token),
                    json={"kind": "photo", "title": "Kelp Scan", "content_base64": photo_b64},
                )
            ).json()["id"]
            b_pdf_doc = (
                await client.post(
                    "/documents",
                    headers=_auth(user_b.token),
                    json={
                        "kind": "pdf",
                        "title": "Kelp Guide",
                        "content_base64": base64.b64encode(pdf_bytes).decode("ascii"),
                    },
                )
            ).json()["id"]
            b_notes_doc = (
                await client.post(
                    "/documents",
                    headers=_auth(user_b.token),
                    json={"kind": "text", "title": "Kelp Notes 2", "text": quote},
                )
            ).json()["id"]

            assert (await client.post(f"/documents/{a_pdf_doc}/prepare", headers=_auth(user_a.token))).json()["status"] == "ready"
            assert (await client.post(f"/documents/{a_scan_doc}/prepare", headers=_auth(user_a.token))).json()["status"] == "needs_review"
            assert (await client.post(f"/documents/{b_pdf_doc}/prepare", headers=_auth(user_b.token))).json()["status"] == "ready"
            assert (await client.post(f"/documents/{b_notes_doc}/prepare", headers=_auth(user_b.token))).json()["status"] == "ready"

            # Exercise scan review draft and image for A.
            a_review = await client.get(f"/documents/{a_scan_doc}/review", headers=_auth(user_a.token))
            assert a_review.status_code == 200 and len(a_review.json()["pages"]) == 1
            a_img = await client.get(f"/documents/{a_scan_doc}/review/1/image", headers=_auth(user_a.token))
            assert a_img.status_code == 200 and a_img.headers["content-type"] == "image/png"
            assert a_img.headers["cache-control"] == "private, no-store"
            assert a_img.headers["x-content-type-options"] == "nosniff"

            # Owner access on A & B full study flows (2 low scores -> weak mastery + scheduled due review).
            a_topics = (await client.get(f"/documents/{a_pdf_doc}/topics", headers=_auth(user_a.token))).json()
            b_topics = (await client.get(f"/documents/{b_pdf_doc}/topics", headers=_auth(user_b.token))).json()
            b2_topics = (await client.get(f"/documents/{b_notes_doc}/topics", headers=_auth(user_b.token))).json()
            a_topic_id, b_topic_id, b2_topic_id = a_topics[0]["id"], b_topics[0]["id"], b2_topics[0]["id"]

            def _exercise_owner_pair(doc_id, topic_id, token):
                async def run():
                    q1 = await client.post(
                        "/questions",
                        headers=_auth(token),
                        json={"document_id": doc_id, "topic_id": topic_id, "kind": "causal", "language": "en"},
                    )
                    assert q1.status_code == 200
                    _assert_no_private_fields(q1.json())
                    q1_id = q1.json()["id"]

                    att1 = await client.post(
                        "/attempts",
                        headers=_auth(token),
                        json={"question_id": q1_id, "answer": "Weak answer 1"},
                    )
                    assert att1.status_code == 200 and att1.json()["score"] < 60
                    _assert_no_private_fields(att1.json())

                    q2 = await client.post(
                        "/questions",
                        headers=_auth(token),
                        json={"document_id": doc_id, "topic_id": topic_id, "kind": "causal", "language": "en"},
                    )
                    att2 = await client.post(
                        "/attempts",
                        headers=_auth(token),
                        json={"question_id": q2.json()["id"], "answer": "Weak answer 2"},
                    )
                    assert att2.status_code == 200
                    ask_res = await client.post(
                        "/ask",
                        headers=_auth(token),
                        json={"document_id": doc_id, "question": "How does kelp get light?", "language": "en"},
                    )
                    assert ask_res.status_code == 200 and ask_res.json()["status"] == "answered"
                    _assert_no_private_fields(ask_res.json())
                    chunk_id = ask_res.json()["evidence"][0]["chunk_id"]
                    chunk_res = await client.get(f"/documents/{doc_id}/chunks/{chunk_id}", headers=_auth(token))
                    assert chunk_res.status_code == 200 and quote in chunk_res.json()["content"]
                    return q1_id, chunk_id

                return run()

            a_q_id, a_chunk_id = await _exercise_owner_pair(a_pdf_doc, a_topic_id, user_a.token)
            b_q_id, b_chunk_id = await _exercise_owner_pair(b_pdf_doc, b_topic_id, user_b.token)

            # Advance clock so due reviews exist for both A and B.
            store.advance(days=interval_for_stage(1) + 1)
            a_mastery = await client.get("/mastery", headers=_auth(user_a.token))
            a_reviews = await client.get("/reviews?due_only=true", headers=_auth(user_a.token))
            assert a_mastery.status_code == 200 and a_mastery.json()[0]["is_weak"] is True
            assert a_reviews.status_code == 200 and len(a_reviews.json()) == 1 and a_reviews.json()[0]["is_due"] is True
            _assert_no_private_fields(a_mastery.json())
            _assert_no_private_fields(a_reviews.json())
            assert not any("cycle_id" in json.dumps(row) for row in a_reviews.json())

            # Transcribe audio without persisting anything.
            pre_storage_count = len(store.storage_objects)
            tr = await client.post(
                "/transcribe",
                headers=_auth(user_a.token),
                json={"document_id": a_pdf_doc, "audio_base64": wav_b64, "media_type": "audio/wav", "language": "en"},
            )
            assert tr.status_code == 200 and "kelp canopy" in tr.json()["text"]
            assert len(store.storage_objects) == pre_storage_count

            # Cross-learner denial (Learner B vs every A path, query, and body ID) & same-owner cross-doc ID substitution.
            b_hdr = _auth(user_b.token)
            for method, path, body in [
                ("GET", f"/documents/{a_pdf_doc}", None),
                ("DELETE", f"/documents/{a_pdf_doc}", None),
                ("POST", f"/documents/{a_pdf_doc}/prepare", None),
                ("GET", f"/documents/{a_pdf_doc}/topics", None),
                ("GET", f"/documents/{a_pdf_doc}/pdf", None),
                ("GET", f"/documents/{a_pdf_doc}/chunks/{a_chunk_id}", None),
                ("GET", f"/documents/{a_scan_doc}/review", None),
                ("GET", f"/documents/{a_scan_doc}/review/1/image", None),
                ("POST", f"/documents/{a_scan_doc}/review/1/confirm", {"text": "hack"}),
                ("POST", f"/documents/{a_scan_doc}/review/1/skip", None),
                ("POST", f"/documents/{a_scan_doc}/review/1/retry", None),
                ("GET", f"/mastery?document_id={a_pdf_doc}", None),
                ("GET", f"/reviews?document_id={a_pdf_doc}", None),
                ("POST", "/questions", {"document_id": a_pdf_doc, "topic_id": a_topic_id, "kind": "causal", "language": "en"}),
                ("POST", "/questions", {"document_id": b_pdf_doc, "topic_id": a_topic_id, "kind": "causal", "language": "en"}),
                ("POST", "/questions", {"document_id": b_notes_doc, "topic_id": b_topic_id, "kind": "causal", "language": "en"}),
                ("POST", "/attempts", {"question_id": a_q_id, "answer": "spoof"}),
                ("POST", "/ask", {"document_id": a_pdf_doc, "question": "Kelp?", "language": "en"}),
                ("POST", "/transcribe", {"document_id": a_pdf_doc, "audio_base64": wav_b64, "media_type": "audio/wav", "language": "en"}),
                ("GET", f"/documents/{b_pdf_doc}/chunks/{a_chunk_id}", None),
                ("GET", f"/documents/{b_notes_doc}/chunks/{b_chunk_id}", None),
            ]:
                resp = await client.request(method, path, headers=b_hdr, json=body)
                assert resp.status_code == 404, f"Expected 404 for B {method} {path} body={body}, got {resp.status_code}"
            assert b_topic_id != b2_topic_id and b_q_id is not None

            # Verify Learner A's PDF bytes and scan draft rows exist before deletion, and count before/after rows.
            a_pdf_uuid = UUID(a_pdf_doc)
            a_scan_uuid = UUID(a_scan_doc)
            before_a_pdf = store.counts_for_document(a_pdf_uuid)
            before_a_scan = store.counts_for_document(a_scan_uuid)
            before_b = store.counts_for_owner(user_b.id)
            assert before_a_pdf["chunks"] > 0 and before_a_pdf["topics"] > 0
            assert before_a_pdf["questions"] == 2 and before_a_pdf["question_rubrics"] == 2
            assert before_a_pdf["attempts"] == 2 and before_a_pdf["mastery"] == 1 and before_a_pdf["reviews"] == 1
            assert before_a_scan["ocr_pages"] == 1
            assert f"{user_a.id}/{a_pdf_doc}/source.pdf" in store.storage_objects
            assert f"{user_a.id}/{a_scan_doc}/source.pdf" in store.storage_objects

            # Section B: Delete A's docs -> Storage objects + all derived DB rows disappear; URLs 404; B survives.
            del_pdf = await client.delete(f"/documents/{a_pdf_doc}", headers=_auth(user_a.token))
            assert del_pdf.status_code == 204
            del_scan = await client.delete(f"/documents/{a_scan_doc}", headers=_auth(user_a.token))
            assert del_scan.status_code == 204

            assert f"{user_a.id}/{a_pdf_doc}/source.pdf" not in store.storage_objects
            assert f"{user_a.id}/{a_scan_doc}/source.pdf" not in store.storage_objects
            after_a = store.counts_for_owner(user_a.id)
            assert all(count == 0 for count in after_a.values()), f"A leftovers survived deletion: {after_a}"
            assert store.counts_for_owner(user_b.id) == before_b

            # Formerly valid URLs fail afterward.
            for gone_method, gone_path in [
                ("GET", f"/documents/{a_pdf_doc}"),
                ("GET", f"/documents/{a_pdf_doc}/pdf"),
                ("GET", f"/documents/{a_pdf_doc}/chunks/{a_chunk_id}"),
                ("GET", f"/documents/{a_pdf_doc}/topics"),
                ("GET", f"/documents/{a_scan_doc}/review"),
                ("GET", f"/documents/{a_scan_doc}/review/1/image"),
                ("GET", f"/mastery?document_id={a_pdf_doc}"),
                ("GET", f"/reviews?document_id={a_pdf_doc}"),
                ("DELETE", f"/documents/{a_pdf_doc}"),
            ]:
                gone = await client.request(gone_method, gone_path, headers=_auth(user_a.token))
                assert gone.status_code == 404

            assert (await client.get("/documents", headers=_auth(user_a.token))).json() == []
            assert (await client.get("/mastery", headers=_auth(user_a.token))).json() == []
            assert (await client.get("/reviews", headers=_auth(user_a.token))).json() == []
            # Ensure Learner B's PDF object and citation endpoint remain valid.
            b_pdf_get = await client.get(f"/documents/{b_pdf_doc}/pdf", headers=_auth(user_b.token))
            assert b_pdf_get.status_code == 200 and b_pdf_get.content == pdf_bytes
            b_chunk_get = await client.get(f"/documents/{b_pdf_doc}/chunks/{b_chunk_id}", headers=_auth(user_b.token))
            assert b_chunk_get.status_code == 200 and quote in b_chunk_get.json()["content"]

    asyncio.run(scenario())
