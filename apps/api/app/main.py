import os
import threading
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app import tutor
from app.config import Settings
from app.limits import LimitRequestBody, RateLimitConfig, RateLimiter
from app.reviews import Clock, utc_now
from app.routes import router
from app.supabase import NoopCookieJar


class Health(BaseModel):
    status: Literal["ok"] = "ok"


@asynccontextmanager
async def _lifespan(api: FastAPI):
    api.state.supabase_http = httpx.AsyncClient(
        limits=httpx.Limits(max_keepalive_connections=20, max_connections=50, keepalive_expiry=30.0),
        cookies=NoopCookieJar(),
        follow_redirects=False,
        trust_env=False,
        timeout=15,
    )
    if not os.getenv("PYTEST_CURRENT_TEST"):
        threading.Thread(target=tutor.warm_encoder, daemon=True).start()
    try:
        yield
    finally:
        await api.state.supabase_http.aclose()


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    rate_limiter: RateLimiter | None = None,
    rate_limit_config: RateLimitConfig | None = None,
) -> FastAPI:
    config = settings or Settings.from_env()
    effective_rl_config = rate_limit_config or RateLimitConfig(enabled=config.rate_limit_enabled)
    api = FastAPI(title="GroundTutor AI", version="0.2.0", lifespan=_lifespan)
    api.state.settings = config
    api.state.clock = clock or utc_now
    api.state.rate_limiter = rate_limiter or RateLimiter(effective_rl_config)
    api.add_middleware(LimitRequestBody)
    api.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.cors_origins),
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    api.include_router(router)

    @api.get("/health")
    def health() -> Health:
        return Health()

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
        issues = [
            {"loc": issue["loc"], "msg": issue["msg"], "type": issue["type"]}
            for issue in error.errors()
        ]
        return JSONResponse({"detail": issues}, status_code=422)

    @api.exception_handler(Exception)
    async def unexpected_error(_request: Request, _error: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": {"code": "internal_error", "message": "Something went wrong. Try again."}},
            status_code=500,
        )

    return api


app = create_app()
