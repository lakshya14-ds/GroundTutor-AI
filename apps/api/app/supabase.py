from collections.abc import AsyncIterator
from dataclasses import dataclass
from http.cookiejar import CookieJar
from typing import Annotated, Any
from uuid import UUID

import httpx
from fastapi import Depends, HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from app.config import Settings
from app.contracts import Session
from app.limits import (
    RateLimiter,
    enforce_rate_limit,
    extract_client_ip,
    rate_limit_exception,
)

BUCKET = "study-materials"
bearer = HTTPBearer(auto_error=False)


class NoopCookieJar(CookieJar):
    """CookieJar that drops Set-Cookie headers so pooled clients never leak cookies."""

    def extract_cookies(self, response: Any, request: Any) -> None:  # type: ignore[override]
        return None

    def set_cookie(self, cookie: Any) -> None:  # type: ignore[override]
        return None

    def add_cookie_header(self, request: Any) -> None:  # type: ignore[override]
        return None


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
    except httpx.RequestError:
        raise HTTPException(502, "Supabase is temporarily unavailable") from None


def ensure_success(response: httpx.Response) -> httpx.Response:
    if response.status_code == 429:
        raise HTTPException(429, "Supabase request limit reached")
    if not response.is_success:
        raise HTTPException(502, "Supabase could not complete the request")
    return response


def parse_json(response: httpx.Response, *, expect: type[dict] | type[list] = dict) -> Any:
    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(502, "Supabase could not complete the request") from None
    if not isinstance(payload, expect):
        raise HTTPException(502, "Supabase could not complete the request")
    return payload


def make_client(settings: Settings, token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.supabase_url,
        headers={"apikey": settings.supabase_publishable_key, "Authorization": f"Bearer {token}"},
        cookies=NoopCookieJar(),
        follow_redirects=False,
        trust_env=False,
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


def _check_auth_failure_limit(request: Request, *, record: bool) -> None:
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    settings = getattr(request.app.state, "settings", None)
    trust_proxy = bool(getattr(settings, "trust_proxy_headers", False))
    ip_key = extract_client_ip(request, trust_proxy_headers=trust_proxy)
    retry_after = (
        limiter.check_and_record("auth_failures", ip_key=ip_key)
        if record
        else limiter.is_limited("auth_failures", ip_key=ip_key)
    )
    if retry_after is not None:
        raise rate_limit_exception(retry_after)


async def get_learner(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
) -> AsyncIterator[Learner]:
    rejected = HTTPException(401, "A valid learner access token is required", {"WWW-Authenticate": "Bearer"})
    _check_auth_failure_limit(request, record=False)
    if credentials is None or not credentials.credentials:
        _check_auth_failure_limit(request, record=True)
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
            _check_auth_failure_limit(request, record=True)
            raise rejected
        payload = parse_json(ensure_success(response), expect=dict)
        if payload.get("role") != "authenticated":
            _check_auth_failure_limit(request, record=True)
            raise rejected
        try:
            session = Session.model_validate(payload)
        except ValidationError:
            raise HTTPException(502, "Supabase could not complete the request") from None
        yield Learner(session, scoped)  # type: ignore[arg-type]
        return

    async with make_client(settings, credentials.credentials) as client:
        response = await upstream(client, "GET", "/auth/v1/user")
        if response.status_code in {400, 401, 403}:
            _check_auth_failure_limit(request, record=True)
            raise rejected
        payload = parse_json(ensure_success(response), expect=dict)
        if payload.get("role") != "authenticated":
            _check_auth_failure_limit(request, record=True)
            raise rejected
        try:
            session = Session.model_validate(payload)
        except ValidationError:
            raise HTTPException(502, "Supabase could not complete the request") from None
        yield Learner(session, client)


def require_rate_limit(bucket: str):
    """FastAPI dependency factory enforcing per-learner and per-IP rate limits."""

    def dependency(request: Request, learner: CurrentLearner) -> None:
        enforce_rate_limit(request, bucket, user_id=str(learner.session.id))

    return Depends(dependency)


CurrentLearner = Annotated[Learner, Depends(get_learner)]
