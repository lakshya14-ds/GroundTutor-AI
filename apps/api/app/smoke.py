"""Run first-hour integration checks from the API environment."""

import argparse
import os
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict

META_ENDPOINT = "https://api.meta.ai/v1/chat/completions"
DEFAULT_MODEL = "muse-spark-1.3"


class SparkCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str


def check_spark() -> str:
    model = os.environ.get("META_SPARK_MODEL", DEFAULT_MODEL)
    response = httpx.post(
        META_ENDPOINT,
        headers={"Authorization": f"Bearer {os.environ['META_API_KEY']}"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": "What is the capital of France?"}],
            "reasoning_effort": "low",
            "max_completion_tokens": 512,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "spark_smoke",
                    "strict": True,
                    "schema": SparkCheck.model_json_schema(),
                },
            },
        },
        timeout=45,
    )
    response.raise_for_status()
    payload = response.json()
    choice = payload["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise ValueError("Spark response did not finish normally")
    result = SparkCheck.model_validate_json(choice["message"]["content"])
    if result.answer.strip().casefold() != "paris":
        raise ValueError("Unexpected answer to Spark smoke prompt")
    return f"{model} returned HTTP {response.status_code} and schema-valid JSON"


def check_db() -> str:
    with psycopg.connect(
        os.environ["DATABASE_URL"], connect_timeout=10, sslmode="require"
    ) as connection:
        if connection.execute("SELECT 1").fetchone() != (1,):
            raise ValueError("Unexpected database smoke result")
    return "PostgreSQL SELECT 1 succeeded over TLS"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("spark", "db", "all"))
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parents[3] / ".env", encoding="utf-8-sig")
    checks = {
        "spark": ("META_API_KEY", check_spark),
        "db": ("DATABASE_URL", check_db),
    }
    failed = False
    for name in checks if args.service == "all" else (args.service,):
        variable, check = checks[name]
        if not os.environ.get(variable):
            print(f"{name}: missing {variable}")
            failed = True
            continue

        try:
            print(f"{name}: {check()}")
        except httpx.HTTPStatusError as error:
            print(f"{name}: Meta returned HTTP {error.response.status_code}")
            failed = True
        except psycopg.ProgrammingError:
            print(f"{name}: check the PostgreSQL URI saved in DATABASE_URL")
            failed = True
        except (httpx.RequestError, psycopg.Error, KeyError, TypeError, ValueError, IndexError) as error:
            print(f"{name}: check failed ({type(error).__name__})")
            failed = True

    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
