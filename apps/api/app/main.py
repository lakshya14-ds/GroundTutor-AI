from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import Settings
from app.limits import LimitRequestBody
from app.reviews import Clock, utc_now
from app.routes import router


class Health(BaseModel):
    status: Literal["ok"] = "ok"


def create_app(settings: Settings | None = None, *, clock: Clock | None = None) -> FastAPI:
    config = settings or Settings.from_env()
    api = FastAPI(title="GroundTutor AI", version="0.2.0")
    api.state.settings = config
    api.state.clock = clock or utc_now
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

    return api


app = create_app()
