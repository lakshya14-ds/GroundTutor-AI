import asyncio

import httpx

from app.config import Settings
from app.main import create_app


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
        assert "501" in paths["/transcribe"]["post"]["responses"]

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

    exercise(check)
