"""Deterministic offline E2E stack (Fake Supabase + FastAPI/Uvicorn + built Next.js).

Uses ``tests.fake_supabase`` and deterministic scripted Spark/Voice doubles
explicitly so Playwright exercises the real Next.js production build and real
FastAPI routes over loopback HTTP with zero external network or credential use.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from pytest import MonkeyPatch

from app.config import Settings
from app.main import create_app
from tests.fake_supabase import (
    FakeDbConnection,
    FakeStore,
    ProviderFaults,
    _dispatch_supabase_request,
    install_scripted_providers,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WEB_DIR = REPO_ROOT / "apps" / "web"
NEXT_BIN = REPO_ROOT / "node_modules" / "next" / "dist" / "bin" / "next"
E2E_DIST_DIR = ".next-e2e"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_supabase_handler(store: FakeStore) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def _send_cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")

        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            req = httpx.Request(
                self.command,
                f"http://127.0.0.1{self.path}",
                headers={k: v for k, v in self.headers.items()},
                content=body,
            )
            try:
                resp = _dispatch_supabase_request(store, req)
            except Exception:  # noqa: BLE001 - simulate upstream outage on unhandled handler fault
                resp = httpx.Response(502, json={"error": "fake_upstream_failure"})
            self.send_response(resp.status_code)
            self._send_cors()
            for key, value in resp.headers.items():
                if key.lower() in {"transfer-encoding", "content-length", "connection"}:
                    continue
                self.send_header(key, value)
            payload = resp.content
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if payload:
                self.wfile.write(payload)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._send_cors()
            self.end_headers()

        def do_GET(self) -> None:
            self._handle()

        def do_POST(self) -> None:
            self._handle()

        def do_DELETE(self) -> None:
            self._handle()

        def log_message(self, *_args: Any) -> None:
            return

    return _Handler


@dataclass
class E2EEnvironment:
    """Running deterministic local browser-test stack and mutable test doubles."""

    base_url: str
    api_url: str
    supabase_url: str
    store: FakeStore
    faults: ProviderFaults


def _wait_http_ok(url: str, *, timeout_s: float = 45.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_error: str | None = None
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=2.0)
            if resp.status_code == 200:
                return
            last_error = f"HTTP {resp.status_code}"
        except httpx.RequestError as exc:
            last_error = type(exc).__name__
        time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {url} ({last_error})")


@contextmanager
def launch_e2e_environment():
    """Start Fake Supabase, FastAPI/Uvicorn, and Next.js production server cleanly."""
    sb_port = _free_port()
    api_port = _free_port()
    web_port = _free_port()
    supabase_url = f"http://127.0.0.1:{sb_port}"
    api_url = f"http://127.0.0.1:{api_port}"
    web_url = f"http://127.0.0.1:{web_port}"

    store = FakeStore()
    mp = MonkeyPatch()
    faults = install_scripted_providers(mp)
    from app.retrieval.embeddings import TestEncoder
    from app.retrieval.testing import WhitespaceTokenizer

    mp.setenv("DATABASE_URL", "postgresql://e2e:e2e@127.0.0.1:5432/e2e")
    mp.setenv("META_API_KEY", "e2e-deterministic-double-key")
    mp.setattr("app.tutor.psycopg.connect", lambda *_a, **_k: FakeDbConnection(store))
    mp.setattr("app.tutor.get_encoder", lambda: TestEncoder())
    mp.setattr("app.tutor.window_tokenizer", WhitespaceTokenizer)

    sb_server = ThreadingHTTPServer(("127.0.0.1", sb_port), _make_supabase_handler(store))
    sb_thread = threading.Thread(target=sb_server.serve_forever, daemon=True)
    sb_thread.start()

    api_app = create_app(
        Settings(
            supabase_url=supabase_url,
            supabase_publishable_key="e2e-publishable-key",
            cors_origins=(web_url, f"http://localhost:{web_port}"),
            rate_limit_enabled=False,
        ),
        clock=store.now,
    )
    uv_config = uvicorn.Config(
        api_app,
        host="127.0.0.1",
        port=api_port,
        log_level="warning",
        access_log=False,
    )
    uv_server = uvicorn.Server(uv_config)
    uv_thread = threading.Thread(target=uv_server.run, daemon=True)
    uv_thread.start()

    env = dict(os.environ)
    env["NEXT_PUBLIC_API_URL"] = api_url
    env["NEXT_DIST_DIR"] = E2E_DIST_DIR
    env["NEXT_TELEMETRY_DISABLED"] = "1"
    # Build Next.js against the deterministic E2E API URL inside an isolated distDir,
    # restoring tsconfig.json because Next.js auto-adds custom distDir type includes.
    tsconfig_path = WEB_DIR / "tsconfig.json"
    tsconfig_before = tsconfig_path.read_bytes()
    try:
        subprocess.run(
            ["node", str(NEXT_BIN), "build"],
            cwd=str(WEB_DIR),
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    finally:
        if tsconfig_path.read_bytes() != tsconfig_before:
            tsconfig_path.write_bytes(tsconfig_before)

    web_proc = subprocess.Popen(
        ["node", str(NEXT_BIN), "start", "-H", "127.0.0.1", "-p", str(web_port)],
        cwd=str(WEB_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_http_ok(f"{api_url}/health")
        _wait_http_ok(web_url)
        # Smoke check /auth/config points to our fake Supabase URL cleanly.
        cfg = httpx.get(f"{api_url}/auth/config", timeout=5.0).json()
        assert cfg["supabase_url"] == supabase_url, json.dumps(cfg)
        yield E2EEnvironment(
            base_url=web_url,
            api_url=api_url,
            supabase_url=supabase_url,
            store=store,
            faults=faults,
        )
    finally:
        if web_proc.poll() is None:
            web_proc.terminate()
            try:
                web_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                web_proc.kill()
        if web_proc.stdout is not None:
            web_proc.stdout.close()
        uv_server.should_exit = True
        uv_thread.join(timeout=5)
        sb_server.shutdown()
        sb_server.server_close()
        mp.undo()
        shutil.rmtree(WEB_DIR / E2E_DIST_DIR, ignore_errors=True)
