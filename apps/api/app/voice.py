"""Spoken-answer transcription through Meta Voice Transcribe.

The file endpoint accepts only mono 16-bit PCM WAV at 16 or 24 kHz, so the
browser converts its MediaRecorder capture to that exact shape before upload
and this module re-validates every byte server-side: RIFF/WAVE structure,
PCM format, channel count, sample rate, and duration derived from the real
`data` chunk size. Requests are multipart `request` JSON plus the `audio`
clip over `POST /v1/asr/transcribe` with `Accept: application/json`, using
model `muse-voice-transcribe-1.0` in single-turn mode with a language bias
taken from the request language.

Transcription is stateless: audio is never persisted, logged, or retried
automatically. One typed call either returns bounded text or a typed failure;
the UI offers manual retry. Transcripts go to the answer textarea for learner
review and follow the normal grading path only through an explicit submit.
"""

from __future__ import annotations

import json
import struct
from typing import Protocol

import httpx

from app.contracts import AUDIO_LIMIT
from app.smoke import META_ENDPOINT

VOICE_ENDPOINT = META_ENDPOINT.split("/v1/")[0] + "/v1/asr/transcribe"
VOICE_MODEL = "muse-voice-transcribe-1.0"
VOICE_AUDIO_ENCODING = "WAV"
VOICE_TIMEOUT_S = 60.0

MAX_DURATION_S = 120
MAX_TRANSCRIPT_CHARS = 10000
SAMPLE_RATES = (16000, 24000)

LANGUAGE_BIAS = {"en": ["English"], "hi": ["Hindi"]}


class VoiceError(Exception):
    """Typed transcription failure with a safe public message.

    ``str(error)`` never contains audio bytes, transcripts, bearer tokens, or
    provider response bodies.
    """

    def __init__(self, code: str, public_message: str) -> None:
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message


def _fail_invalid(message: str) -> VoiceError:
    return VoiceError("transcribe_invalid", message)


def _fail_unavailable(message: str) -> VoiceError:
    return VoiceError("transcribe_unavailable", message)


def validate_wav(data: bytes) -> float:
    """Validate WAV bytes; return the duration in seconds.

    Requires a RIFF/WAVE container with mono 16-bit integer PCM at 16 or
    24 kHz and a non-empty `data` chunk of at most ``MAX_DURATION_S``.
    Raises ``VoiceError`` with ``transcribe_invalid`` otherwise.
    """
    if len(data) > AUDIO_LIMIT:
        raise _fail_invalid("This recording is too large. Record a shorter answer.")
    if len(data) < 44:
        raise _fail_invalid("This recording could not be read. Try recording again.")
    if data[0:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise _fail_invalid("This recording could not be read. Try recording again.")
    channels = sample_rate = bits = None
    data_size: int | None = None
    offset = 12
    try:
        while offset + 8 <= len(data):
            chunk_id, chunk_size = struct.unpack_from("<4sI", data, offset)
            body = offset + 8
            if chunk_id == b"fmt ":
                if chunk_size < 16 or body + 16 > len(data):
                    break
                audio_format, channels, sample_rate, _, _, bits = struct.unpack_from(
                    "<HHIIHH", data, body
                )
                if audio_format != 1:
                    channels = None
            elif chunk_id == b"data":
                data_size = min(chunk_size, max(0, len(data) - body))
            offset = body + chunk_size + (chunk_size % 2)
    except struct.error:
        raise _fail_invalid("This recording could not be read. Try recording again.") from None
    if (
        channels != 1
        or bits != 16
        or sample_rate not in SAMPLE_RATES
        or not data_size
        or data_size < 2
        or data_size % 2 != 0
    ):
        raise _fail_invalid("This recording could not be read. Try recording again.")
    duration = data_size / (sample_rate * 2)
    if duration > MAX_DURATION_S:
        raise _fail_invalid("This recording is too long. Keep answers under two minutes.")
    return duration


class VoiceClient(Protocol):
    """Raw transcription seam (real voice client or test double)."""

    def transcribe_raw(self, *, audio: bytes, language: str) -> str: ...


class MetaVoiceClient:
    """Muse Voice Transcribe file client over plain httpx."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = VOICE_MODEL,
        endpoint: str = VOICE_ENDPOINT,
        timeout_s: float = VOICE_TIMEOUT_S,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        self.api_key = api_key
        self.model = model
        self.endpoint = endpoint
        self.timeout_s = timeout_s

    def transcribe_raw(self, *, audio: bytes, language: str) -> str:
        """POST one clip; return the raw response body for validation."""
        settings = {
            "model": self.model,
            "audioEncoding": VOICE_AUDIO_ENCODING,
            "mode": "PUSH_TO_TALK",
            "languageBias": LANGUAGE_BIAS.get(language, ["English"]),
        }
        try:
            response = httpx.post(
                self.endpoint,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                },
                files={
                    "request": (None, json.dumps(settings), "application/json"),
                    "audio": ("recording.wav", audio, "audio/wav"),
                },
                timeout=self.timeout_s,
            )
        except httpx.TimeoutException:
            raise _fail_unavailable(
                "Transcription timed out. Try recording again."
            ) from None
        except httpx.RequestError:
            raise _fail_unavailable(
                "Transcription is temporarily unavailable. Try again in a moment."
            ) from None
        if response.status_code == 429 or response.status_code >= 500:
            raise _fail_unavailable(
                "Transcription is temporarily unavailable. Try again in a moment."
            )
        if response.status_code == 400:
            raise _fail_invalid(
                "This recording was rejected. Try recording again."
            )
        if not response.is_success:
            raise _fail_unavailable(
                "Transcription is temporarily unavailable. Try again in a moment."
            )
        return response.text


def parse_transcript(body: str) -> str:
    """Extract and bound transcript text from a buffered JSON reply."""
    try:
        payload = json.loads(body)
    except ValueError:
        raise _fail_invalid(
            "Transcription returned an unusable reply. Try recording again."
        ) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("transcript"), str):
        raise _fail_invalid(
            "Transcription returned an unusable reply. Try recording again."
        )
    text = payload["transcript"].replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    if not text:
        raise _fail_invalid(
            "No speech was recognized. Try recording again in a quieter spot."
        )
    if len(text) > MAX_TRANSCRIPT_CHARS:
        raise _fail_invalid("This transcript is too long. Record a shorter answer.")
    return text


def transcribe_audio(client: VoiceClient, *, audio: bytes, language: str) -> str:
    """Validate one clip and return its transcript text.

    Makes exactly one provider call with no automatic retry; the learner
    retries explicitly from the UI. Raises ``VoiceError`` on invalid input,
    empty or malformed output, and provider outages.
    """
    if language not in ("en", "hi"):
        raise ValueError("unknown language")
    validate_wav(audio)
    try:
        body = client.transcribe_raw(audio=audio, language=language)
    except VoiceError:
        raise
    except Exception:  # noqa: BLE001 - voice clients may raise arbitrary transport/runtime errors
        raise _fail_unavailable(
            "Transcription is temporarily unavailable. Try again in a moment."
        ) from None
    return parse_transcript(body)
