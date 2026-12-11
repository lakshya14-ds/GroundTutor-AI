from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="GroundTutor AI", version="0.1.0")


class Health(BaseModel):
    status: Literal["ok"] = "ok"


@app.get("/health")
def health() -> Health:
    return Health()
