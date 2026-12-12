"""Voice gates: offline service, hosted isolation, live transcription.

Phase A (offline, deterministic doubles): WAV validation, duration and size
bounds, provider-double success and failure mapping, transcript bounds, and
the public DTO boundary.

Phase B (hosted test database): the trusted worker transcribes for the owner,
denies a peer and missing documents, blocks pending and needs_review sources,
and leaves attempts, topics, chunks, mastery, and Storage objects untouched.

Phase C (live Meta Voice Transcribe): synthesizes a spoken sentence locally,
transcribes it through the real endpoint, and asserts the expected words come
back. Skips cleanly without a model key or local speech synthesis.

Run from the repo root::

    uv run --directory apps/api python -m scripts.check_voice
"""

import base64
import io
import json
import subprocess
import tempfile
import wave
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
from dotenv import dotenv_values, load_dotenv
from fastapi import HTTPException

from app import tutor
from app.contracts import TranscribeRequest, Transcript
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


def make_wav(*, seconds=1.0, rate=16000, channels=1, bits=16, tag=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(bits // 8)
        wav.setframerate(rate)
        wav.writeframes(b"\x00" * int(seconds * rate * channels * bits // 8))
    raw = buffer.getvalue()
    if tag != 1:
        raw = raw[:20] + tag.to_bytes(2, "little") + raw[22:]
    return raw


class ScriptedClient:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def transcribe_raw(self, *, audio, language):
        self.calls.append((audio, language))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def phase_a() -> None:
    assert validate_wav(make_wav(rate=16000)) == 1.0
    assert validate_wav(make_wav(rate=24000, seconds=2.0)) == 2.0
    for bad in (
        b"short",
        make_wav(channels=2),
        make_wav(rate=8000),
        make_wav(tag=6),
        make_wav(seconds=0),
    ):
        try:
            validate_wav(bad)
        except VoiceError as error:
            assert error.code == "transcribe_invalid", error.code
        else:
            raise AssertionError("bad clip was accepted")
    try:
        validate_wav(b"x" * (AUDIO_LIMIT + 1))
    except VoiceError as error:
        assert error.code == "transcribe_invalid", error.code
        assert "too large" in str(error)
    else:
        raise AssertionError("oversized clip was accepted")

    good = ScriptedClient(json.dumps({"transcript": "Spoken answer."}))
    audio = make_wav()
    assert transcribe_audio(good, audio=audio, language="en") == "Spoken answer."
    assert len(good.calls) == 1
    failing = ScriptedClient(VoiceError("transcribe_unavailable", "down"))
    try:
        transcribe_audio(failing, audio=audio, language="en")
    except VoiceError as error:
        assert error.code == "transcribe_unavailable"
    else:
        raise AssertionError("outage was swallowed")
    assert len(failing.calls) == 1
    try:
        parse_transcript(json.dumps({"transcript": "x" * (MAX_TRANSCRIPT_CHARS + 1)}))
    except VoiceError as error:
        assert error.code == "transcribe_invalid"
    else:
        raise AssertionError("overlong transcript was accepted")

    encoded = base64.b64encode(audio).decode("ascii")
    data = TranscribeRequest.model_validate(
        {
            "document_id": "11111111-1111-4111-8111-111111111111",
            "audio_base64": encoded,
            "media_type": "audio/wav",
            "language": "en",
        }
    )
    assert data.audio_bytes() == audio
    assert Transcript(text="Hi.").model_dump() == {"text": "Hi."}
    print("Phase A PASS: validation, doubles, errors, and DTO boundary.")


def signup(project: httpx.Client) -> UUID:
    response = project.post("/auth/v1/signup", json={})
    response.raise_for_status()
    return UUID(response.json()["user"]["id"])


def counts(db, users):
    tables = (
        "public.attempts", "public.topics", "public.topic_evidence", "public.chunks",
        "public.mastery", "public.documents", "public.ocr_pages",
    )
    return {
        table: db.execute(
            f"select count(*) from {table} where owner_id = any(%s)",
            ([str(user) for user in users],),
        ).fetchone()[0]
        for table in tables
    }


def phase_b(db, project: httpx.Client) -> None:
    owner_a, owner_b = signup(project), signup(project)
    users = [owner_a, owner_b]
    try:
        ready_id, pending_id, review_id = uuid4(), uuid4(), uuid4()
        for doc_id, title, status in (
            (ready_id, "Voice ready", "ready"),
            (pending_id, "Voice pending", "pending"),
            (review_id, "Voice review", "needs_review"),
        ):
            db.execute(
                "insert into public.documents (id, owner_id, title, kind, status, source_text)"
                " values (%s, %s, %s, 'text', %s, 'x')",
                (doc_id, owner_a, title, status),
            )
        db.commit()
        before = counts(db, users)
        storage_before = db.execute(
            "select count(*) from storage.objects where bucket_id = 'study-materials'"
        ).fetchone()[0]

        audio = make_wav(seconds=2.0)
        ok = ScriptedClient(json.dumps({"transcript": "The mitochondria makes energy."}))
        result = tutor.transcribe_answer(
            db, "key", "model", owner_a, ready_id, audio, "en", voice_client=ok
        )
        assert isinstance(result, Transcript)
        assert result.text == "The mitochondria makes energy."
        assert ok.calls == [(audio, "en")]

        for owner_id, doc_id, expected in (
            (owner_b, ready_id, 404),
            (owner_a, uuid4(), 404),
            (owner_a, pending_id, 409),
            (owner_a, review_id, 409),
        ):
            try:
                tutor.transcribe_answer(
                    db, "key", "model", owner_id, doc_id, audio, "en", voice_client=ok
                )
            except HTTPException as error:
                assert error.status_code == expected, (expected, error.status_code)
            else:
                raise AssertionError(f"unscoped transcribe was allowed ({expected})")

        assert counts(db, users) == before, "transcription wrote derived rows"
        storage_after = db.execute(
            "select count(*) from storage.objects where bucket_id = 'study-materials'"
        ).fetchone()[0]
        assert storage_after == storage_before, "transcription stored objects"
        print("Phase B PASS: ownership, readiness, and zero persistence.")
    finally:
        db.rollback()
        db.execute(
            "delete from auth.users where id = any(%s) and is_anonymous",
            ([str(user) for user in users],),
        )
        db.commit()


def synthesize(text: str, path: Path) -> bool:
    """Render speech to 16 kHz mono WAV with local SAPI; False if unavailable."""
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(1, 16000, 16, 1, 32000, 2, $null); "
        "$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$voice.SetOutputToWaveFile('{path}', $format); "
        f"$voice.Speak('{text}'); $voice.SetOutputToNull(); $voice.Dispose()"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0 and path.exists() and path.stat().st_size > 1000


def phase_c(api_key: str) -> None:
    sentence = "The quick brown fox jumps over the lazy dog"
    with tempfile.TemporaryDirectory() as scratch:
        clip = Path(scratch) / "speech.wav"
        if not synthesize(sentence, clip):
            print("Phase C SKIP: local speech synthesis is unavailable.")
            return
        audio = clip.read_bytes()
    duration = validate_wav(audio)
    assert 0 < duration <= MAX_DURATION_S, duration
    text = transcribe_audio(MetaVoiceClient(api_key=api_key), audio=audio, language="en")
    for word in ("quick", "brown", "fox"):
        assert word in text.lower(), f"missing {word!r} in {text!r}"
    print(f"Phase C PASS: live transcription recognized {len(text)} chars in {duration:.1f}s of speech.")


def main() -> None:
    repo = Path(__file__).resolve().parents[3]
    load_dotenv(repo / ".env", encoding="utf-8-sig")
    env = dotenv_values(repo / ".env", encoding="utf-8-sig")
    phase_a()
    if env.get("DATABASE_URL") and env.get("SUPABASE_URL"):
        with (
            psycopg.connect(env["DATABASE_URL"], sslmode="require", connect_timeout=15) as db,
            httpx.Client(
                base_url=env["SUPABASE_URL"],
                headers={"apikey": env["SUPABASE_PUBLISHABLE_KEY"]},
                timeout=20,
            ) as project,
        ):
            phase_b(db, project)
    else:
        print("Phase B SKIP: hosted test database or model key is unavailable.")
    if not env.get("META_API_KEY"):
        print("Phase C SKIP: META_API_KEY is not set; live transcription unavailable.")
        return
    phase_c(env["META_API_KEY"])


if __name__ == "__main__":
    main()
