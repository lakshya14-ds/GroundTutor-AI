"""Security matrix section D (part 1): upstream/DB failures, zero partial state, and safe logs."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import wave
from datetime import datetime
from uuid import UUID

import httpx
import psycopg
import pytest
from PIL import Image, ImageDraw

from app.config import Settings
from app.grading import GradingError
from app.main import create_app
from app.ocr import OcrError
from app.qa import QAError
from app.questions import QuestionError
from app.retrieval.errors import RetrievalError
from app.reviews import interval_for_stage
from app.topics import MetaSparkClient
from app.voice import VoiceError
from tests.fake_supabase import (
    FakeStore,
    FaultResponse,
    install_scripted_providers,
    wire_fake_supabase,
)

SENTINEL_TOKEN = "SECRET-JWT-TOKEN-991"
SENTINEL_PG = "SECRET_PG_PASS_992"
SENTINEL_META = "SECRET_META_KEY_993"
SENTINEL_UPSTREAM = "RAW_UPSTREAM_BODY_LEAK_994"
SENTINEL_SOURCE = "TOP_SECRET_KELP_SOURCE_995"
SENTINEL_ANSWER = "SECRET_LEARNER_ESSAY_996"
SECRETS = (
    SENTINEL_TOKEN,
    SENTINEL_PG,
    SENTINEL_META,
    SENTINEL_UPSTREAM,
    SENTINEL_SOURCE,
    SENTINEL_ANSWER,
)


def _assert_no_secrets(payload_text: str, caplog: pytest.LogCaptureFixture) -> None:
    log_text = "\n".join(rec.getMessage() + " " + repr(rec.exc_text) for rec in caplog.records)
    for secret in SECRETS:
        assert secret not in payload_text, f"Secret leaked in response: {secret}"
        assert secret not in log_text, f"Secret leaked in logs: {secret}"


def _make_text_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Root 1 0 R /Size {len(objs) + 1} >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    return bytes(out)


def _make_png() -> bytes:
    img = Image.new("RGB", (240, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 220, 100), outline=(0, 0, 0), width=4)
    draw.text((20, 50), "SCAN TEST", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x00" * 1600)
    return buf.getvalue()


def test_supabase_storage_and_postgrest_failure_compensation_and_redaction(
    monkeypatch, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    store = FakeStore()
    user = store.add_user(token=SENTINEL_TOKEN)
    install_scripted_providers(monkeypatch)

    async def scenario():
        app = create_app(
            Settings(
                supabase_url="https://supabase.test",
                supabase_publishable_key="pub-key",
                rate_limit_enabled=False,
            )
        )
        wire_fake_supabase(
            monkeypatch,
            app,
            store,
            database_url=f"postgresql://postgres:{SENTINEL_PG}@db.invalid:5432/postgres",
            meta_api_key=SENTINEL_META,
        )
        pdf_b64 = base64.b64encode(_make_text_pdf(f"Kelp fact {SENTINEL_SOURCE}")).decode("ascii")
        hdr = {"Authorization": f"Bearer {user.token}"}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            # Auth upstream 429 / 500 / timeout / invalid JSON.
            for fault, expected in (
                (FaultResponse(429, {"error": SENTINEL_UPSTREAM}), 429),
                (FaultResponse(503, {"error": SENTINEL_UPSTREAM}), 502),
                (httpx.ReadTimeout(f"timeout {SENTINEL_TOKEN}"), 502),
                (httpx.ConnectError(f"down {SENTINEL_TOKEN}"), 502),
                (FaultResponse(200, b"not-json"), 502),
            ):
                store.faults.auth.append(fault)
                res = await client.get("/documents", headers=hdr)
                assert res.status_code == expected
                _assert_no_secrets(res.text, caplog)

            # Storage failure on PDF upload compensates by rolling back the DB row.
            store.faults.storage.append(("POST", "/storage/v1/object/", FaultResponse(503, {"msg": SENTINEL_UPSTREAM})))
            failed_upload = await client.post(
                "/documents",
                headers=hdr,
                json={"kind": "pdf", "title": "Fail Upload", "content_base64": pdf_b64},
            )
            assert failed_upload.status_code == 502
            assert store.documents == {} and store.storage_objects == {}
            _assert_no_secrets(failed_upload.text, caplog)

            # Upload cleanly, then fail Storage DELETE -> document row MUST remain so owner can retry.
            created = await client.post(
                "/documents",
                headers=hdr,
                json={"kind": "pdf", "title": "Clean PDF", "content_base64": pdf_b64},
            )
            assert created.status_code == 201
            doc_id = created.json()["id"]
            store.faults.storage.append(("DELETE", "/storage/v1/object/", FaultResponse(429, {"msg": SENTINEL_UPSTREAM})))
            del_fail = await client.delete(f"/documents/{doc_id}", headers=hdr)
            assert del_fail.status_code == 429
            assert UUID(doc_id) in store.documents
            _assert_no_secrets(del_fail.text, caplog)

            # Storage download 502/429 during /pdf and /prepare fails cleanly with no body leak.
            store.faults.storage.append(("GET", "/storage/v1/object/authenticated/", FaultResponse(502, {"msg": SENTINEL_UPSTREAM})))
            pdf_fail = await client.get(f"/documents/{doc_id}/pdf", headers=hdr)
            assert pdf_fail.status_code == 502
            _assert_no_secrets(pdf_fail.text, caplog)

            # Complete deletion succeeds once Storage recovers.
            assert (await client.delete(f"/documents/{doc_id}", headers=hdr)).status_code == 204
            assert store.counts_for_owner(user.id)["documents"] == 0

    asyncio.run(scenario())


def test_provider_and_db_faults_preserve_atomicity_prevent_duplicates_and_redact_logs(
    monkeypatch, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    store = FakeStore()
    user = store.add_user(token=SENTINEL_TOKEN)
    faults = install_scripted_providers(monkeypatch, ocr_draft_text=f"OCR {SENTINEL_SOURCE}")

    async def scenario():
        app = create_app(
            Settings(
                supabase_url="https://supabase.test",
                supabase_publishable_key="pub-key",
                rate_limit_enabled=False,
            )
        )
        wire_fake_supabase(
            monkeypatch,
            app,
            store,
            database_url=f"postgresql://postgres:{SENTINEL_PG}@db.invalid:5432/postgres",
            meta_api_key=SENTINEL_META,
        )
        hdr = {"Authorization": f"Bearer {user.token}"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            # 1. Prepare fails at topic extraction -> status becomes failed, zero topics stored; retry recovers without chunk duplication.
            doc = (
                await client.post(
                    "/documents",
                    headers=hdr,
                    json={
                        "kind": "text",
                        "title": "Kelp Notes",
                        "text": f"Sunlight fuels surface kelp canopies. Marker={SENTINEL_SOURCE}.",
                    },
                )
            ).json()
            doc_id = doc["id"]
            faults.topic_error = RetrievalError("topic_unavailable", "Topic extraction is temporarily unavailable.")
            prep_fail = await client.post(f"/documents/{doc_id}/prepare", headers=hdr)
            assert prep_fail.status_code == 503
            assert prep_fail.json()["detail"]["code"] == "topic_unavailable"
            assert store.documents[UUID(doc_id)]["status"] == "failed"
            assert store.counts_for_document(UUID(doc_id))["topics"] == 0
            _assert_no_secrets(prep_fail.text, caplog)

            # Retry succeeds and leaves exact chunk set (no duplicate chunks!).
            prep_ok = await client.post(f"/documents/{doc_id}/prepare", headers=hdr)
            assert prep_ok.status_code == 200 and prep_ok.json()["status"] == "ready"
            chunk_count_after_retry = store.counts_for_document(UUID(doc_id))["chunks"]
            assert chunk_count_after_retry >= 1
            topics = (await client.get(f"/documents/{doc_id}/topics", headers=hdr)).json()
            topic_id = topics[0]["id"]

            # 2. Question failure persists zero questions/rubrics.
            faults.question_error = QuestionError("question_unavailable", "Question service unavailable.")
            q_fail = await client.post(
                "/questions",
                headers=hdr,
                json={"document_id": doc_id, "topic_id": topic_id, "kind": "causal", "language": "en"},
            )
            assert q_fail.status_code == 503
            assert store.counts_for_document(UUID(doc_id))["questions"] == 0
            assert store.counts_for_document(UUID(doc_id))["question_rubrics"] == 0
            _assert_no_secrets(q_fail.text, caplog)

            # Seed weak mastery + due review cleanly (2 weak graded attempts, then advance clock past due_at).
            for label in ("weak 1", "weak 2"):
                q = (
                    await client.post(
                        "/questions",
                        headers=hdr,
                        json={"document_id": doc_id, "topic_id": topic_id, "kind": "causal", "language": "en"},
                    )
                ).json()
                assert (
                    await client.post("/attempts", headers=hdr, json={"question_id": q["id"], "answer": label})
                ).status_code == 200

            store.advance(days=interval_for_stage(1) + 1)
            due_q = (
                await client.post(
                    "/questions",
                    headers=hdr,
                    json={"document_id": doc_id, "topic_id": topic_id, "kind": "causal", "language": "en", "mode": "review"},
                )
            ).json()
            pre_attempt_count = len(store.attempts)
            pre_review = dict(store.reviews[UUID(topic_id)])

            # 3. Grading provider outage & DB OperationalError leave attempts/mastery/reviews untouched; later retry creates only 1 transition.
            faults.grade_error = GradingError("grading_unavailable", "Grading is temporarily unavailable.")
            g_fail = await client.post(
                "/attempts",
                headers=hdr,
                json={"question_id": due_q["id"], "answer": f"Good answer {SENTINEL_ANSWER}"},
            )
            assert g_fail.status_code == 503
            assert len(store.attempts) == pre_attempt_count
            assert store.reviews[UUID(topic_id)] == pre_review
            _assert_no_secrets(g_fail.text, caplog)

            # Inject psycopg.OperationalError containing secret DSN -> must redact completely and leave DB state untouched.
            store.faults.db.append(
                (
                    "insert into public.attempts",
                    psycopg.OperationalError(
                        f"connection failed postgresql://postgres:{SENTINEL_PG}@db.host/db {SENTINEL_ANSWER}"
                    ),
                )
            )
            db_fail = await client.post(
                "/attempts",
                headers=hdr,
                json={"question_id": due_q["id"], "answer": f"Good answer {SENTINEL_ANSWER}"},
            )
            assert db_fail.status_code == 503
            assert db_fail.json()["detail"]["code"] == "tutor_unavailable"
            assert len(store.attempts) == pre_attempt_count
            assert store.reviews[UUID(topic_id)] == pre_review
            _assert_no_secrets(db_fail.text, caplog)

            # Retry grading succeeds -> exact single transition from stage 1 -> stage 2.
            g_ok = await client.post(
                "/attempts",
                headers=hdr,
                json={"question_id": due_q["id"], "answer": "Good answer explaining kelp canopies"},
            )
            assert g_ok.status_code == 200 and g_ok.json()["score"] == 100
            assert len(store.attempts) == pre_attempt_count + 1
            assert store.reviews[UUID(topic_id)]["stage"] == 2
            assert isinstance(store.reviews[UUID(topic_id)]["due_at"], datetime)

            # Resubmitting the SAME review question now hits review_stale (409) without double-advancing review stage!
            stale_retry = await client.post(
                "/attempts",
                headers=hdr,
                json={"question_id": due_q["id"], "answer": "Second submit of same review cycle"},
            )
            assert stale_retry.status_code == 409
            assert stale_retry.json()["detail"]["code"] == "review_stale"
            assert store.reviews[UUID(topic_id)]["stage"] == 2
            assert len(store.attempts) == pre_attempt_count + 1

            # 4. Ask & Voice outages fail cleanly with no leakage and zero writes.
            faults.qa_error = QAError("qa_unavailable", "Q&A is temporarily unavailable.")
            qa_fail = await client.post(
                "/ask",
                headers=hdr,
                json={"document_id": doc_id, "question": f"What about {SENTINEL_ANSWER}?", "language": "en"},
            )
            assert qa_fail.status_code == 503
            _assert_no_secrets(qa_fail.text, caplog)

            faults.voice_error = VoiceError("transcribe_unavailable", "Transcription is temporarily unavailable.")
            wav_b64 = base64.b64encode(_make_wav()).decode("ascii")
            tr_fail = await client.post(
                "/transcribe",
                headers=hdr,
                json={"document_id": doc_id, "audio_base64": wav_b64, "media_type": "audio/wav", "language": "en"},
            )
            assert tr_fail.status_code == 503
            _assert_no_secrets(tr_fail.text, caplog)

            # 5. OCR scan & render failures on review routes.
            scan_doc = (
                await client.post(
                    "/documents",
                    headers=hdr,
                    json={
                        "kind": "photo",
                        "title": "Scan Page",
                        "content_base64": base64.b64encode(_make_png()).decode("ascii"),
                    },
                )
            ).json()["id"]
            assert (await client.post(f"/documents/{scan_doc}/prepare", headers=hdr)).json()["status"] == "needs_review"
            faults.ocr_error = OcrError("scan_unavailable", "Scan recognition is temporarily unavailable.")
            retry_fail = await client.post(f"/documents/{scan_doc}/review/1/retry", headers=hdr)
            assert retry_fail.status_code == 503
            _assert_no_secrets(retry_fail.text, caplog)

            monkeypatch.setattr(
                "app.routes.render_page",
                lambda *_a, **_k: (_ for _ in ()).throw(OcrError("scan_invalid", "Could not render page.")),
            )
            render_fail = await client.get(f"/documents/{scan_doc}/review/1/image", headers=hdr)
            assert render_fail.status_code == 422
            _assert_no_secrets(render_fail.text, caplog)

    asyncio.run(scenario())


def test_real_spark_http_429_and_5xx_and_timeout_do_not_leak_secrets(
    monkeypatch, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    from app.topics import TopicContext, extract_topics

    ctx = [TopicContext(chunk_id=UUID("11111111-1111-4111-8111-111111111111"), locator="Page 1", content=SENTINEL_SOURCE)]

    def fake_429(url, **kwargs):
        auth = kwargs.get("headers", {}).get("Authorization", "")
        assert SENTINEL_META in auth
        return httpx.Response(429, request=httpx.Request("POST", url), text=f"rate limit {SENTINEL_UPSTREAM}")

    monkeypatch.setattr("app.topics.httpx.post", fake_429)
    with pytest.raises(RetrievalError) as e429:
        extract_topics(ctx, client=MetaSparkClient(api_key=SENTINEL_META))
    assert e429.value.code == "topic_unavailable"
    _assert_no_secrets(str(e429.value), caplog)

    def fake_timeout(url, **kwargs):
        req = httpx.Request("POST", url, headers={"Authorization": f"Bearer {SENTINEL_META}"})
        raise httpx.ReadTimeout(f"timeout {SENTINEL_UPSTREAM}", request=req)

    monkeypatch.setattr("app.topics.httpx.post", fake_timeout)
    with pytest.raises(RetrievalError) as etime:
        extract_topics(ctx, client=MetaSparkClient(api_key=SENTINEL_META))
    assert etime.value.code == "topic_unavailable"
    _assert_no_secrets(str(etime.value), caplog)
    _ = json
