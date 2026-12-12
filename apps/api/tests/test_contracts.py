import asyncio
from uuid import UUID

import httpx

from app.config import Settings
from app.contracts import Session
from app.main import create_app
from app.supabase import Learner, get_learner


def exercise(check):
    async def run():
        app = create_app(Settings(cors_origins=("https://tutor.example",)))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await check(client)

    asyncio.run(run())


def test_study_routes_require_bearer_and_publish_openapi():
    async def check(client):
        assert (await client.get("/documents")).status_code == 401
        paths = (await client.get("/openapi.json")).json()["paths"]
        assert paths["/documents"]["post"]["security"] == [{"HTTPBearer": []}]
        assert "503" in paths["/questions"]["post"]["responses"]
        transcribe = paths["/transcribe"]["post"]
        assert transcribe["security"] == [{"HTTPBearer": []}]
        assert "409" in transcribe["responses"] and "503" in transcribe["responses"]
        assert "501" not in transcribe["responses"]

    exercise(check)


def test_review_routes_require_bearer_and_transcribe_is_guarded():
    async def check(client):
        document_id = "00000000-0000-4000-8000-000000000000"
        assert (await client.post("/transcribe", json={
            "document_id": document_id, "audio_base64": "eA==",
            "media_type": "audio/wav", "language": "en",
        })).status_code == 401
        assert (await client.get(f"/documents/{document_id}/review")).status_code == 401
        assert (await client.get(f"/documents/{document_id}/review/1/image")).status_code == 401
        assert (
            await client.post(f"/documents/{document_id}/review/1/confirm", json={"text": "x"})
        ).status_code == 401
        assert (await client.post(f"/documents/{document_id}/review/1/skip")).status_code == 401
        assert (await client.post(f"/documents/{document_id}/review/1/retry")).status_code == 401
        paths = (await client.get("/openapi.json")).json()["paths"]
        review = paths["/documents/{document_id}/review"]["get"]
        assert review["security"] == [{"HTTPBearer": []}]
        assert review["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
            "ReviewState"
        )
        confirm = paths["/documents/{document_id}/review/{page_number}/confirm"]["post"]
        assert confirm["security"] == [{"HTTPBearer": []}]
        assert "409" in confirm["responses"] and "503" in confirm["responses"]
        schema = paths["/transcribe"]["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert schema["$ref"].endswith("TranscribeRequest")

    exercise(check)


def test_cors_allows_only_configured_origins():
    async def check(client):
        headers = {
            "Origin": "https://tutor.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        }
        allowed = await client.options("/documents", headers=headers)
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "https://tutor.example"

        blocked = await client.options("/documents", headers={**headers, "Origin": "https://other.example"})
        assert blocked.status_code == 400
        assert "access-control-allow-origin" not in blocked.headers

    exercise(check)


def test_upload_limit_checks_declared_and_streamed_body(monkeypatch):
    monkeypatch.setattr("app.limits.REQUEST_LIMIT", 16)

    async def check(client):
        oversized = await client.post("/documents", content=b" " * 17)
        assert oversized.status_code == 413

        async def chunks():
            yield b" " * 10
            yield b" " * 7

        streamed = await client.post("/documents", content=chunks(), headers={"Content-Type": "application/json"})
        assert streamed.status_code == 413

    exercise(check)


def test_validation_does_not_echo_learner_input():
    async def check(client):
        private_input = "nonpublic fixture text"
        response = await client.post(
            "/documents",
            headers={"Authorization": "Bearer fixture-token", "Content-Type": "application/json"},
            content=f'{{"text":"{private_input}"',
        )
        assert response.status_code == 422
        assert private_input not in response.text


def test_question_request_rejects_client_difficulty_and_publishes_difficulty_schema():
    async def run():
        app = create_app(Settings(cors_origins=("https://tutor.example",)))

        async def fake_learner():
            async with httpx.AsyncClient() as client:
                yield Learner(
                    Session(id=UUID("00000000-0000-4000-8000-000000000001"), is_anonymous=True),
                    client,
                )

        app.dependency_overrides[get_learner] = fake_learner
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            spec = (await client.get("/openapi.json")).json()
            schemas = spec["components"]["schemas"]
            assert "difficulty" in schemas["Question"]["properties"]
            assert "mode" in schemas["Question"]["properties"]
            assert "mode" in schemas["QuestionRequest"]["properties"]
            assert "difficulty" in schemas["Topic"]["properties"]
            assert "difficulty" in schemas["Mastery"]["properties"]
            for field in ("topic_title", "document_title", "difficulty", "stage", "interval_days", "due_at", "is_due"):
                assert field in schemas["Review"]["properties"]
            assert "cycle_id" not in schemas["Review"]["properties"]
            assert "owner_id" not in schemas["Review"]["properties"]
            assert "difficulty" not in schemas["QuestionRequest"]["properties"]
            for forbidden in ("stage", "due_at", "cycle_id", "owner_id"):
                assert forbidden not in schemas["QuestionRequest"]["properties"]
            reviews_get = spec["paths"]["/reviews"]["get"]
            assert reviews_get["security"] == [{"HTTPBearer": []}]
            param_names = {item["name"] for item in reviews_get["parameters"]}
            assert {"due_only", "document_id", "limit", "offset"} <= param_names
            for payload in (
                {
                    "document_id": "00000000-0000-4000-8000-000000000000",
                    "topic_id": "00000000-0000-4000-8000-000000000000",
                    "kind": "causal",
                    "language": "en",
                    "difficulty": "hard",
                },
                {
                    "document_id": "00000000-0000-4000-8000-000000000000",
                    "topic_id": "00000000-0000-4000-8000-000000000000",
                    "kind": "causal",
                    "language": "en",
                    "stage": 2,
                    "due_at": "2026-12-13T00:00:00Z",
                },
            ):
                bad = await client.post("/questions", json=payload)
                assert bad.status_code == 422
                assert any(item["type"] == "extra_forbidden" for item in bad.json()["detail"])

    asyncio.run(run())


def test_shared_supabase_pool_keeps_learner_headers_isolated():
    seen_auth: list[tuple[str, str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(
            (
                request.url.path,
                request.headers.get("authorization"),
                request.headers.get("prefer"),
            )
        )
        if request.url.path == "/auth/v1/user":
            token = request.headers.get("authorization", "")
            uid = "00000000-0000-4000-8000-000000000001" if token.endswith("tok-a") else "00000000-0000-4000-8000-000000000002"
            return httpx.Response(200, json={"id": uid, "role": "authenticated", "is_anonymous": True})
        return httpx.Response(200, json=[])

    async def run():
        app = create_app(
            Settings(
                supabase_url="https://supabase.example",
                supabase_publishable_key="pub-key",
                cors_origins=("https://tutor.example",),
            )
        )
        async with app.router.lifespan_context(app):
            pool = app.state.supabase_http
            await pool.aclose()
            app.state.supabase_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                first = await client.get("/documents", headers={"Authorization": "Bearer tok-a"})
                second = await client.get("/documents", headers={"Authorization": "Bearer tok-b"})
                assert first.status_code == 200 and second.status_code == 200
            assert ("/auth/v1/user", "Bearer tok-a", None) in seen_auth
            assert ("/auth/v1/user", "Bearer tok-b", None) in seen_auth
            assert [auth for path, auth, _ in seen_auth if path == "/rest/v1/documents"] == [
                "Bearer tok-a",
                "Bearer tok-b",
            ]

    asyncio.run(run())
