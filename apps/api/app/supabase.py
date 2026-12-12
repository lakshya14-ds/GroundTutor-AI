from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import Depends, HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings
from app.contracts import Session

BUCKET = "study-materials"
bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Learner:
    session: Session
    client: httpx.AsyncClient

    def scoped(self, **filters: str) -> dict[str, str]:
        return {**filters, "owner_id": f"eq.{self.session.id}"}

    def pdf_path(self, document_id: UUID) -> str:
        return f"{self.session.id}/{document_id}/source.pdf"


async def upstream(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> httpx.Response:
    try:
        return await client.request(method, path, **kwargs)
    except httpx.RequestError as error:
        raise HTTPException(502, "Supabase is temporarily unavailable") from error


def ensure_success(response: httpx.Response) -> httpx.Response:
    if response.status_code == 429:
        raise HTTPException(429, "Supabase request limit reached")
    if not response.is_success:
        raise HTTPException(502, "Supabase could not complete the request")
    return response


def make_client(settings: Settings, token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.supabase_url,
        headers={"apikey": settings.supabase_publishable_key, "Authorization": f"Bearer {token}"},
        timeout=15,
    )


class _ScopedClient:
    """Per-request auth scope delegating to the shared keep-alive AsyncClient."""

    def __init__(self, pool: httpx.AsyncClient, *, base_url: str, headers: dict[str, str]) -> None:
        self._pool = pool
        self._base_url = base_url.rstrip("/")
        self._headers = headers

    async def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        extra_headers = kwargs.pop("headers", None) or {}
        url = path if path.startswith("http") else f"{self._base_url}/{path.lstrip('/')}"
        return await self._pool.request(method, url, headers={**self._headers, **extra_headers}, **kwargs)


async def get_learner(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
) -> AsyncIterator[Learner]:
    rejected = HTTPException(401, "A valid learner access token is required", {"WWW-Authenticate": "Bearer"})
    if credentials is None or not credentials.credentials:
        raise rejected
    settings: Settings = request.app.state.settings
    if not (settings.supabase_url and settings.supabase_publishable_key):
        raise HTTPException(503, "Supabase configuration is required")

    shared_pool: httpx.AsyncClient | None = getattr(request.app.state, "supabase_http", None)
    if shared_pool is not None:
        scoped = _ScopedClient(
            shared_pool,
            base_url=settings.supabase_url,
            headers={"apikey": settings.supabase_publishable_key, "Authorization": f"Bearer {credentials.credentials}"},
        )
        response = await upstream(scoped, "GET", "/auth/v1/user")  # type: ignore[arg-type]
        if response.status_code in {400, 401, 403}:
            raise rejected
        payload = ensure_success(response).json()
        if payload.get("role") != "authenticated":
            raise rejected
        yield Learner(Session.model_validate(payload), scoped)  # type: ignore[arg-type]
        return

    async with make_client(settings, credentials.credentials) as client:
        response = await upstream(client, "GET", "/auth/v1/user")
        if response.status_code in {400, 401, 403}:
            raise rejected
        payload = ensure_success(response).json()
        if payload.get("role") != "authenticated":
            raise rejected
        yield Learner(Session.model_validate(payload), client)


CurrentLearner = Annotated[Learner, Depends(get_learner)]
