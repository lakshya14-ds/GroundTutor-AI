"""Shared Muse Spark structured-completion transport.

One strict-JSON chat completion helper reusing the verified Model API
configuration. Transport and provider-side failures raise
:class:`SparkUnavailable`; recoverable malformed envelopes raise
:class:`SparkInvalidEnvelope`. Services map these onto their own typed errors
and retry budgets. (``topics.py`` predates this helper and keeps its own
proven client.)
"""

from __future__ import annotations

import httpx

from app.smoke import DEFAULT_MODEL, META_ENDPOINT

SPARK_TIMEOUT_S = 60.0
SPARK_MAX_COMPLETION_TOKENS = 2048


class SparkUnavailable(Exception):
    """Transport failure or provider-side rejection; do not retry blindly."""


class SparkInvalidEnvelope(Exception):
    """Recoverable malformed completion envelope; retry within budget."""


def complete_structured(
    *,
    api_key: str,
    system: str,
    user: str,
    name: str,
    schema: dict,
    model: str = DEFAULT_MODEL,
    endpoint: str = META_ENDPOINT,
    timeout_s: float = SPARK_TIMEOUT_S,
    max_completion_tokens: int = SPARK_MAX_COMPLETION_TOKENS,
) -> str:
    """POST one strict-JSON completion; return the assistant content."""
    if not api_key:
        raise ValueError("api_key is required")
    try:
        response = httpx.post(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "reasoning_effort": "low",
                "max_completion_tokens": max_completion_tokens,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": name, "strict": True, "schema": schema},
                },
            },
            timeout=timeout_s,
        )
    except httpx.RequestError as error:
        raise SparkUnavailable("Spark transport failed.") from error
    if response.status_code == 429 or not response.is_success:
        raise SparkUnavailable(f"Spark returned HTTP {response.status_code}.")
    try:
        payload = response.json()
        choice = payload["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise SparkInvalidEnvelope("Spark reply had no usable content.") from None
    if choice.get("finish_reason") != "stop":
        raise SparkInvalidEnvelope("Spark reply did not finish normally.")
    if not isinstance(content, str) or not content.strip():
        raise SparkInvalidEnvelope("Spark reply had no usable content.")
    return content
