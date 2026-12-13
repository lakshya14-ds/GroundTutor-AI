"use client";

import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { IconMic } from "@/components/ui/icons";

import ErrorNotice from "./error-notice";
import type { Language, Transcript, TutorApi } from "./tutor-api";

export const MAX_RECORDING_MS = 120000;
// Stop just under the server limit so the final clip always validates.
const AUTO_STOP_MS = MAX_RECORDING_MS - 500;
const MAX_ENCODED_BYTES = 8 * 1024 * 1024;
const TARGET_RATE = 16000;

type Phase = "idle" | "requesting" | "recording" | "encoding" | "sending" | "error";

function pickMimeType(): string | null {
  if (typeof MediaRecorder === "undefined") return null;
  for (const mime of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"]) {
    if (MediaRecorder.isTypeSupported(mime)) return mime;
  }
  return "";
}

function formatElapsed(ms: number) {
  const total = Math.floor(ms / 1000);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function encodeWav(samples: Float32Array, sampleRate: number): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const writeAscii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };
  writeAscii(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  writeAscii(8, "WAVE");
  writeAscii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeAscii(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

function blobToBase64(blob: Blob): Promise<string> {
  return blob.arrayBuffer().then((buffer) => {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
  });
}

export default function VoiceRecorder({ api, documentId, language, currentAnswer, disabled, onTranscript }: {
  api: TutorApi;
  documentId: string;
  language: Language;
  currentAnswer: string;
  disabled: boolean;
  onTranscript: (text: string, base: string) => void;
}) {
  const [supported, setSupported] = useState<boolean | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<Error | null>(null);
  const answerRef = useRef(currentAnswer);
  const session = useRef<{
    stream?: MediaStream; recorder?: MediaRecorder; chunks: Blob[]; bytes: number;
    timer?: number; startedAt: number; aborter?: AbortController; settled: boolean;
    mime: string;
  }>({ chunks: [], bytes: 0, startedAt: 0, settled: true, mime: "" });

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- client-only capability probe after hydration
    setSupported(
      typeof navigator !== "undefined"
      && !!navigator.mediaDevices?.getUserMedia
      && pickMimeType() !== null,
    );
  }, []);

  useEffect(() => {
    answerRef.current = currentAnswer;
  });

  useEffect(() => () => stopTracks(), []);

  function stopTracks() {
    const active = session.current;
    active.settled = true;
    window.clearInterval(active.timer);
    if (active.recorder && active.recorder.state !== "inactive") {
      try {
        active.recorder.stop();
      } catch {
        // Already torn down; tracks below still release the microphone.
      }
    }
    active.stream?.getTracks().forEach((track) => track.stop());
    active.aborter?.abort();
    active.stream = undefined;
    active.recorder = undefined;
    active.chunks = [];
    active.bytes = 0;
  }

  function fail(message: string) {
    stopTracks();
    setError(new Error(message));
    setPhase("error");
  }

  async function start() {
    const active = session.current;
    if ((phase !== "idle" && phase !== "error") || !active.settled) return;
    const mime = pickMimeType();
    if (mime === null) {
      setSupported(false);
      return;
    }
    setError(null);
    active.mime = mime;
    setPhase("requesting");
    active.settled = false;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (active.settled) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      active.stream = stream;
      active.chunks = [];
      active.bytes = 0;
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      active.recorder = recorder;
      recorder.ondataavailable = (event: BlobEvent) => {
        if (event.data.size > 0) {
          active.chunks.push(event.data);
          active.bytes += event.data.size;
          if (active.bytes >= MAX_ENCODED_BYTES) finish(false);
        }
      };
      recorder.onstop = () => void encodeAndSend();
      recorder.onerror = () => fail("Recording failed before any audio was captured. Try again.");
      active.startedAt = Date.now();
      setElapsed(0);
      recorder.start(250);
      setPhase("recording");
      active.timer = window.setInterval(() => {
        const done = Date.now() - active.startedAt;
        setElapsed(done);
        if (done >= AUTO_STOP_MS) finish(false);
      }, 250);
    } catch (requestError) {
      if (active.settled) return;
      if (requestError instanceof DOMException && requestError.name === "NotAllowedError") {
        fail("Microphone access was blocked. Allow the microphone in the browser address bar, or type your answer instead.");
      } else if (requestError instanceof DOMException && requestError.name === "NotFoundError") {
        fail("No microphone was found on this device. Type your answer instead.");
      } else {
        fail("Could not start recording. Type your answer instead.");
      }
    }
  }

  function finish(cancelled: boolean) {
    const active = session.current;
    window.clearInterval(active.timer);
    if (cancelled) {
      active.settled = true;
      if (active.recorder) active.recorder.onstop = null;
      stopTracks();
      setError(null);
      setPhase("idle");
      return;
    }
    if (!active.recorder || active.recorder.state === "inactive" || active.settled) return;
    active.settled = true;
    setPhase("encoding");
    try {
      active.recorder.stop();
    } catch {
      fail("Recording stopped unexpectedly. Try again.");
    }
  }

  async function encodeAndSend() {
    const active = session.current;
    try {
      const type = active.mime || active.recorder?.mimeType || "audio/webm";
      const blob = new Blob(active.chunks, { type });
      active.chunks = [];
      if (!blob.size) throw new Error("empty");
      const context = new AudioContext();
      try {
        const decoded = await context.decodeAudioData(await blob.arrayBuffer());
        if (!decoded.duration || !decoded.numberOfChannels) throw new Error("empty");
        const offline = new OfflineAudioContext(1, Math.ceil(decoded.duration * TARGET_RATE), TARGET_RATE);
        const source = offline.createBufferSource();
        source.buffer = decoded;
        source.connect(offline.destination);
        source.start();
        const rendered = await offline.startRendering();
        const wav = encodeWav(rendered.getChannelData(0), TARGET_RATE);
        const base = answerRef.current;
        setPhase("sending");
        const aborter = new AbortController();
        active.aborter = aborter;
        const result = await api.post<Transcript>(
          "/transcribe",
          {
            document_id: documentId,
            audio_base64: await blobToBase64(wav),
            media_type: "audio/wav",
            language,
          },
          aborter.signal,
        );
        stopTracks();
        setPhase("idle");
        onTranscript(result.text, base);
      } finally {
        void context.close();
      }
    } catch (requestError) {
      if (requestError instanceof DOMException && requestError.name === "AbortError") return;
      if (requestError instanceof Error && requestError.message === "empty") {
        fail("No speech was captured. Try recording again.");
      } else if (requestError instanceof Error) {
        fail(requestError.message);
      } else {
        fail("Transcription failed. Try recording again.");
      }
    }
  }

  function cancel() {
    const active = session.current;
    active.aborter?.abort();
    finish(true);
  }

  if (supported === null) return null;
  if (!supported) {
    return (
      <p className="text-sm text-muted-foreground">
        Voice answers need a browser with microphone recording. Type your answer instead.
      </p>
    );
  }
  return (
    <div className="flex flex-col items-start gap-2">
      {(phase === "idle" || phase === "error") && (
        <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={() => void start()}>
          <IconMic />
          <span>{phase === "error" ? "Try recording again" : "Record answer"}</span>
        </Button>
      )}
      {phase === "idle" && (
        <p className="text-xs text-muted-foreground">Up to 2 minutes. You review the text before submitting.</p>
      )}
      {phase === "requesting" && (
        <>
          <p role="status">Waiting for microphone permission…</p>
          <Button type="button" variant="outline" size="sm" onClick={cancel}>Cancel</Button>
        </>
      )}
      {phase === "recording" && (
        <div className="flex flex-col items-start gap-2 rounded-2xl border border-danger/35 bg-surface-orchid/40 px-3.5 py-2.5">
          <p role="status" className="flex items-center gap-2 text-sm font-medium text-foreground">
            <span className="live-dot" aria-hidden="true" />
            <span>Recording <span className="font-mono tabular-nums">{formatElapsed(elapsed)} / 2:00</span>…</span>
          </p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" onClick={() => finish(false)}>Stop and transcribe</Button>
            <Button type="button" variant="outline" size="sm" onClick={cancel}>Cancel</Button>
          </div>
        </div>
      )}
      {phase === "encoding" && <p role="status">Preparing audio…</p>}
      {phase === "sending" && (
        <>
          <p role="status">Transcribing your answer…</p>
          <Button type="button" variant="outline" size="sm" onClick={cancel}>Cancel</Button>
        </>
      )}
      <ErrorNotice error={phase === "error" ? error : null} />
    </div>
  );
}
