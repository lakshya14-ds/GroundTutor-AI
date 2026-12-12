"""Offline voice transcription tests: fixtures, validation, and doubles."""

import base64
import io
import json
import struct
import wave
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException
from pydantic import TypeAdapter

from app import tutor
from app.contracts import TranscribeRequest
from app.voice import (
    AUDIO_LIMIT,
    MAX_DURATION_S,
    MAX_TRANSCRIPT_CHARS,
    MetaVoiceClient,
    VoiceError,
    parse_transcript,
    transcribe_audio,
    validate_wav,
)

DOCUMENT_ID = UUID("11111111-1111-4111-8111-111111111111")
OWNER_ID = UUID("22222222-2222-4222-8222-222222222222")


def make_wav(*, seconds=1.0, rate=16000, channels=1, width=2, format_tag=1):
    frames = int(seconds * rate)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        wav.writeframes(b"\x00" * frames * channels * width)
    raw = buffer.getvalue()
    if format_tag != 1:
        raw = raw[:20] + struct.pack("<H", format_tag) + raw[22:]
    return raw


def test_validate_wav_accepts_supported_shapes():
    assert validate_wav(make_wav(rate=16000)) == pytest.approx(1.0)
    assert validate_wav(make_wav(rate=24000, seconds=2.5)) == pytest.approx(2.5)


def test_validate_wav_rejects_bad_inputs():
    with pytest.raises(VoiceError) as error:
        validate_wav(b"not audio at all, just text bytes here....")
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        validate_wav(make_wav(channels=2))
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        validate_wav(make_wav(rate=8000))
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        validate_wav(make_wav(format_tag=7))
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        validate_wav(make_wav(seconds=0))
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        validate_wav(b"RIFF\x00\x00\x00\x00")
    assert error.value.code == "transcribe_invalid"
    big = make_wav(seconds=1.0) + b"\x00" * (AUDIO_LIMIT + 1)
    with pytest.raises(VoiceError) as error:
        validate_wav(big)
    assert error.value.code == "transcribe_invalid"
    assert "too large" in str(error.value)


def test_validate_wav_rejects_overlong_clips():
    fmt = make_wav(seconds=1.0)[12:36]
    body = b"\x00" * int((MAX_DURATION_S + 1) * 16000 * 2)
    blob = struct.pack("<4sI", b"data", len(body)) + body
    raw = b"RIFF" + struct.pack("<I", 4 + len(fmt) + len(blob)) + b"WAVE" + fmt + blob
    with pytest.raises(VoiceError) as error:
        validate_wav(raw)
    assert error.value.code == "transcribe_invalid"
    assert "two minutes" in str(error.value)


def test_parse_transcript_bounds_and_normalizes():
    assert parse_transcript(json.dumps({"transcript": "  Hello there.  "})) == "Hello there."
    assert (
        parse_transcript(json.dumps({"transcript": "line one\r\nline two\x00"}))
        == "line one\nline two"
    )
    with pytest.raises(VoiceError) as error:
        parse_transcript(json.dumps({"transcript": "   "}))
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        parse_transcript(json.dumps({"transcript": "x" * (MAX_TRANSCRIPT_CHARS + 1)}))
    assert error.value.code == "transcribe_invalid"
    for bad in ("not json", json.dumps({"nope": 1}), json.dumps({"transcript": 42})):
        with pytest.raises(VoiceError) as error:
            parse_transcript(bad)
        assert error.value.code == "transcribe_invalid"


class ScriptedClient:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def transcribe_raw(self, *, audio, language):
        self.calls.append((audio, language))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_transcribe_audio_success_and_single_attempt():
    client = ScriptedClient(json.dumps({"transcript": "Photosynthesis uses sunlight."}))
    audio = make_wav()
    assert transcribe_audio(client, audio=audio, language="en") == "Photosynthesis uses sunlight."
    assert client.calls == [(audio, "en")]
    with pytest.raises(ValueError):
        transcribe_audio(client, audio=audio, language="fr")


def test_transcribe_audio_maps_failures_without_retry():
    audio = make_wav()
    client = ScriptedClient(VoiceError("transcribe_invalid", "bad"))
    with pytest.raises(VoiceError) as error:
        transcribe_audio(client, audio=audio, language="en")
    assert error.value.code == "transcribe_invalid"
    assert len(client.calls) == 1
    exploding = ScriptedClient(RuntimeError("boom"))
    with pytest.raises(VoiceError) as error:
        transcribe_audio(exploding, audio=audio, language="en")
    assert error.value.code == "transcribe_unavailable"
    with pytest.raises(VoiceError) as error:
        transcribe_audio(ScriptedClient("{"), audio=b"junk-bytes-padded----", language="en")
    assert error.value.code == "transcribe_invalid"


def test_voice_client_request_shape_and_mapping(monkeypatch):
    seen = {}

    def fake_post(url, *, headers, files, timeout):
        seen["url"] = url
        seen["headers"] = headers
        seen["files"] = files
        seen["timeout"] = timeout
        request = httpx.Request("POST", url)
        return httpx.Response(200, request=request, json={"transcript": "Hi."})

    monkeypatch.setattr("app.voice.httpx.post", fake_post)
    client = MetaVoiceClient(api_key="secret")
    assert client.transcribe_raw(audio=b"RIFFclip", language="hi") == '{"transcript":"Hi."}'
    assert seen["url"] == "https://api.meta.ai/v1/asr/transcribe"
    assert seen["headers"]["Authorization"] == "Bearer secret"
    assert seen["headers"]["Accept"] == "application/json"
    assert seen["timeout"] == 60.0
    name, settings, settings_type = seen["files"]["request"]
    assert name is None and settings_type == "application/json"
    payload = json.loads(settings)
    assert payload["model"] == "muse-voice-transcribe-1.0"
    assert payload["audioEncoding"] == "WAV"
    assert payload["mode"] == "PUSH_TO_TALK"
    assert payload["languageBias"] == ["Hindi"]
    clip_name, clip_bytes, clip_type = seen["files"]["audio"]
    assert (clip_name, clip_bytes, clip_type) == ("recording.wav", b"RIFFclip", "audio/wav")


def test_voice_client_http_failures(monkeypatch):
    def run_with(status=None, error=None):
        def fake_post(url, **kwargs):
            if error is not None:
                raise error
            return httpx.Response(status, request=httpx.Request("POST", url), text="{}")

        monkeypatch.setattr("app.voice.httpx.post", fake_post)
        return MetaVoiceClient(api_key="secret").transcribe_raw(audio=b"x", language="en")

    with pytest.raises(VoiceError) as error:
        run_with(status=400)
    assert error.value.code == "transcribe_invalid"
    with pytest.raises(VoiceError) as error:
        run_with(status=429)
    assert error.value.code == "transcribe_unavailable"
    with pytest.raises(VoiceError) as error:
        run_with(status=500)
    assert error.value.code == "transcribe_unavailable"
    with pytest.raises(VoiceError) as error:
        run_with(error=httpx.TimeoutException("slow"))
    assert error.value.code == "transcribe_unavailable"
    with pytest.raises(VoiceError) as error:
        run_with(error=httpx.ConnectError("down"))
    assert error.value.code == "transcribe_unavailable"
    with pytest.raises(ValueError):
        MetaVoiceClient(api_key="")


def test_transcribe_request_contract():
    raw = make_wav()
    encoded = base64.b64encode(raw).decode("ascii")
    data = TranscribeRequest.model_validate(
        {
            "document_id": str(DOCUMENT_ID),
            "audio_base64": encoded,
            "media_type": "audio/wav",
            "language": "hi",
        }
    )
    assert data.audio_bytes() == raw
    assert data.language == "hi"
    with pytest.raises(ValueError, match="base64"):
        TranscribeRequest.model_validate(
            {
                "document_id": str(DOCUMENT_ID),
                "audio_base64": "!!!",
                "media_type": "audio/wav",
            }
        ).audio_bytes()
    oversized = TranscribeRequest.model_validate(
        {
            "document_id": str(DOCUMENT_ID),
            "audio_base64": base64.b64encode(b"x" * (6 * 1024 * 1024 + 1)).decode("ascii"),
            "media_type": "audio/wav",
        }
    )
    with pytest.raises(ValueError, match="6 MiB"):
        oversized.audio_bytes()


def test_transcribe_request_rejects_non_wav_media():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        TypeAdapter(TranscribeRequest).validate_python(
            {
                "document_id": str(DOCUMENT_ID),
                "audio_base64": "eA==",
                "media_type": "audio/webm",
            }
        )


class FakeConnection:
    def __init__(self, status="ready"):
        self.status = status

    def execute(self, statement, params=()):
        parent = self

        class Cursor:
            def fetchone(self):
                if "from public.documents" in statement:
                    if parent.status is None:
                        return None
                    return (parent.status,)
                raise AssertionError("unexpected query")

        return Cursor()


def test_transcribe_answer_worker_gates_and_projects():
    client = ScriptedClient(json.dumps({"transcript": "Spoken answer text."}))
    result = tutor.transcribe_answer(
        FakeConnection("ready"), "key", "model", OWNER_ID, DOCUMENT_ID,
        make_wav(), "en", voice_client=client,
    )
    assert result.text == "Spoken answer text."
    assert len(client.calls) == 1
    with pytest.raises(HTTPException) as error:
        tutor.transcribe_answer(
            FakeConnection(None), "key", "model", OWNER_ID, DOCUMENT_ID,
            make_wav(), "en", voice_client=client,
        )
    assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        tutor.transcribe_answer(
            FakeConnection("pending"), "key", "model", OWNER_ID, DOCUMENT_ID,
            make_wav(), "en", voice_client=client,
        )
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "document_not_ready"
    with pytest.raises(VoiceError) as error:
        tutor.transcribe_answer(
            FakeConnection("ready"), "key", "model", OWNER_ID, DOCUMENT_ID,
            b"junk-bytes-padded----", "en", voice_client=client,
        )
    assert error.value.code == "transcribe_invalid"


def test_tutor_error_mapping_for_voice(monkeypatch):
    import app.tutor as tutor_module

    def boom(*args):
        raise VoiceError("transcribe_unavailable", "down")

    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("META_API_KEY", "y")

    class FakeDB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("app.tutor.psycopg.connect", lambda *a, **k: FakeDB())
    with pytest.raises(HTTPException) as error:
        tutor_module.run(boom)
    assert error.value.status_code == 503
    assert error.value.detail == {"code": "transcribe_unavailable", "message": "down"}

    def bad(*args):
        raise VoiceError("transcribe_invalid", "bad clip")

    with pytest.raises(HTTPException) as error:
        tutor_module.run(bad)
    assert error.value.status_code == 422
    monkeypatch.delenv("META_API_KEY")
    with pytest.raises(HTTPException) as error:
        tutor_module.run(boom)
    assert error.value.status_code == 503
