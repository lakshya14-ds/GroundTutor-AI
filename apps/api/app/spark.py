"""Shared Muse Spark structured-completion transport.

One strict-JSON chat completion helper reusing the verified Model API
configuration. Transport and provider-side failures raise
:class:`SparkUnavailable`; recoverable malformed envelopes raise
:class:`SparkInvalidEnvelope`. Services map these onto their own typed errors
and retry budgets. (``topics.py`` predates this helper and keeps its own
proven client.)
"""

from __future__ import annotations

import base64
import re

import httpx

from app.smoke import DEFAULT_MODEL, META_ENDPOINT

SPARK_TIMEOUT_S = 60.0
SPARK_MAX_COMPLETION_TOKENS = 4096


_LIGATURES = (
    ("ffi", "(?:ffi|\ufb03)"),
    ("ffl", "(?:ffl|\ufb04)"),
    ("ff", "(?:ff|\ufb00)"),
    ("fi", "(?:fi|\ufb01)"),
    ("fl", "(?:fl|\ufb02)"),
    ("\ufb03", "(?:ffi|\ufb03)"),
    ("\ufb04", "(?:ffl|\ufb04)"),
    ("\ufb00", "(?:ff|\ufb00)"),
    ("\ufb01", "(?:fi|\ufb01)"),
    ("\ufb02", "(?:fl|\ufb02)"),
)
_SINGLE_QUOTE_CHARS = {"'", "\u2018", "\u2019", "\u02bc"}
_DOUBLE_QUOTE_CHARS = {'"', "\u201c", "\u201d"}
_DASH_CHARS = {"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"}


_INTRA_WORD_HYPHEN = r"(?:-[ \t]*\r?\n[ \t]*)?"


def _quote_token_pattern(token: str) -> str:
    parts: list[str] = []
    idx = 0
    while idx < len(token):
        if parts and token[idx - 1].isalpha() and token[idx].isalpha():
            parts.append(_INTRA_WORD_HYPHEN)
        matched_lig = False
        for seq, pat in _LIGATURES:
            if token.startswith(seq, idx):
                parts.append(pat)
                idx += len(seq)
                matched_lig = True
                break
        if matched_lig:
            continue
        ch = token[idx]
        if ch in _SINGLE_QUOTE_CHARS:
            parts.append("['\u2018\u2019\u02bc]")
        elif ch in _DOUBLE_QUOTE_CHARS:
            parts.append('["\u201c\u201d]')
        elif ch in _DASH_CHARS:
            parts.append(r"[-\u2010-\u2014\u2212]\s*")
        else:
            parts.append(re.escape(ch))
        idx += 1
    return "".join(parts)


def verbatim_span_in_content(quote: str, content: str) -> str | None:
    """Return the exact contiguous slice in ``content`` matching ``quote``.

    Allows PDF extraction differences—whitespace wraps (``\\n`` vs ``' '``),
    end-of-line hyphenation (``-\\n``), curly/straight quotes, dashes, and
    Latin ligatures—while requiring the canonical words in ``content`` verbatim.
    """
    if quote in content:
        return quote
    tokens = quote.split()
    if not tokens:
        return None
    pattern = r"(?:\s+|-\s*\r?\n\s*)".join(_quote_token_pattern(token) for token in tokens)
    match = re.search(pattern, content)
    if match is None:
        return None
    return content[match.start() : match.end()]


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
    images: list[tuple[bytes, str]] | None = None,
    model: str = DEFAULT_MODEL,
    endpoint: str = META_ENDPOINT,
    timeout_s: float = SPARK_TIMEOUT_S,
    max_completion_tokens: int = SPARK_MAX_COMPLETION_TOKENS,
) -> str:
    """POST one strict-JSON completion; return the assistant content.

    ``images`` holds ``(raw bytes, media type)`` pairs, sent as base64 data
    URLs in ``image_url`` content parts on the user message only. Image parts
    are rejected on system or developer messages, so the system instruction
    always stays a plain string.
    """
    if not api_key:
        raise ValueError("api_key is required")
    user_content: str | list[dict] = user
    if images:
        parts: list[dict] = [{"type": "text", "text": user}]
        for raw, media_type in images:
            encoded = base64.b64encode(raw).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{encoded}"}})
        user_content = parts
    try:
        response = httpx.post(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_content},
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
    except httpx.RequestError:
        raise SparkUnavailable("Spark transport failed.") from None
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
