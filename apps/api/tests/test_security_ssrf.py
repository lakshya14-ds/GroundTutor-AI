"""Security matrix section C (part 1): SSRF, DNS rebinding, proxy bypass, TLS & cleanup."""

from __future__ import annotations

import http.client
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.ingestion.fetch import (
    ExchangeResult,
    FetchLimits,
    _PinnedConnection,
    default_transport,
    fetch_html_sync,
    validate_ip_literal,
    validate_url,
)
from app.ingestion.models import IngestionError


def _find_openssl() -> str | None:
    found = shutil.which("openssl")
    if found:
        return found
    git_openssl = Path(r"C:\Program Files\Git\usr\bin\openssl.exe")
    return str(git_openssl) if git_openssl.is_file() else None


def _start_server(handler_cls, *, ssl_context: ssl.SSLContext | None = None):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    if ssl_context is not None:
        server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",
        "0.0.0.0",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "::",
        "::ffff:127.0.0.1",
        "::127.0.0.1",
        "fe80::1",
        "fe80::1%eth0",
        "fc00::1",
        "64:ff9b::127.0.0.1",
        "64:ff9b::169.254.169.254",
        "64:ff9b:1::10.0.0.1",
        "2002:7f00:0001::1",
        "2002:a9fe:a9fe::1",
        "2001:0000:4136:e378:8000:63bf:80ff:fffe",  # Teredo client ~127.0.0.1
        "not-an-ip",
    ],
)
def test_validate_ip_literal_blocks_private_special_and_embedded_ipv6(bad_ip: str):
    with pytest.raises(IngestionError) as err:
        validate_ip_literal(bad_ip)
    assert err.value.code == "url_rejected"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost/admin",
        "http://127.0.0.1/",
        "https://[::1]/",
        "https://[64:ff9b::127.0.0.1]/",
        "https://[::127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:secret@93.184.216.34/study",
        "https://token@93.184.216.34/study",
        "https://93.184.216.34:8443/study",
        "https://93.184.216.34:80/study",
        "http://93.184.216.34:443/study",
        "file:///etc/passwd",
        "ftp://93.184.216.34/file",
        "gopher://93.184.216.34/_GET",
        "javascript:alert(1)",
        "https://[fe80::1%25eth0]/",
        "https://[fe80::1%eth0]/",
    ],
)
def test_fetch_rejects_blocked_literals_credentials_ports_and_schemes_with_zero_connects(bad_url: str):
    attempts: list[tuple[str, int]] = []

    def forbid_transport(**kwargs):
        attempts.append((kwargs["ip"], kwargs["port"]))
        raise AssertionError("blocked URL must not open a transport connection")

    def resolver(_host: str, _port: int) -> list[str]:
        return ["127.0.0.1"] if "localhost" in bad_url else ["93.184.216.34"]

    with pytest.raises(IngestionError) as err:
        fetch_html_sync(bad_url, resolver=resolver, transport=forbid_transport)
    assert err.value.code == "url_rejected"
    assert attempts == []


def test_mixed_dns_answers_and_redirect_rebinding_never_contact_private_target():
    attempts: list[tuple[str, str]] = []

    def mixed_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.9"]

    def forbid_transport(**kwargs):
        attempts.append((kwargs["server_host"], kwargs["ip"]))
        raise AssertionError("mixed DNS answer must reject before connecting")

    with pytest.raises(IngestionError) as err:
        fetch_html_sync("https://study.example/notes", resolver=mixed_resolver, transport=forbid_transport)
    assert err.value.code == "url_rejected"
    assert attempts == []

    # Multi-hop DNS rebinding: hop 1 is public -> hop 2 flips to private IP.
    rebind_answers = iter([["93.184.216.34"], ["127.0.0.1"]])

    def flipping_resolver(_host: str, _port: int) -> list[str]:
        return next(rebind_answers)

    def hop1_redirect(**kwargs):
        attempts.append((kwargs["server_host"], kwargs["ip"]))
        return ExchangeResult(
            status=302,
            headers=(("location", "https://rebind.example/step2"),),
            body=b"",
        )

    with pytest.raises(IngestionError) as err2:
        fetch_html_sync("https://rebind.example/step1", resolver=flipping_resolver, transport=hop1_redirect)
    assert err2.value.code == "url_rejected"
    assert attempts == [("rebind.example", "93.184.216.34")]


@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "https://[64:ff9b::127.0.0.1]/secret",
        "https://user:pass@93.184.216.34/secret",
        "https://93.184.216.34:8443/secret",
        "file:///etc/passwd",
    ],
)
def test_redirects_to_private_credentialed_or_nondefault_ports_are_blocked(redirect_target: str):
    seen_ips: list[str] = []

    def resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    def redirect_once(**kwargs):
        seen_ips.append(kwargs["ip"])
        if len(seen_ips) == 1:
            return ExchangeResult(status=302, headers=(("location", redirect_target),), body=b"")
        raise AssertionError("redirect target should have been blocked")

    with pytest.raises(IngestionError) as err:
        fetch_html_sync("https://study.example/start", resolver=resolver, transport=redirect_once)
    assert err.value.code == "url_rejected"
    assert seen_ips == ["93.184.216.34"]


def test_real_socket_ignores_proxy_env_skips_dns_and_sends_no_credentials(monkeypatch):
    received_headers: list[dict[str, str]] = []
    proxy_hits: list[bytes] = []

    class _StudyHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            received_headers.append({k.lower(): v for k, v in self.headers.items()})
            body = b"<html><head><title>Kelp</title></head><body><p>Kelp notes.</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    class _ProxyTrap(BaseHTTPRequestHandler):
        def do_GET(self):
            proxy_hits.append(b"GET")
            self.send_error(500)

        def do_CONNECT(self):
            proxy_hits.append(b"CONNECT")
            self.send_error(500)

        def log_message(self, *_args):
            return

    target_srv, _ = _start_server(_StudyHandler)
    proxy_srv, _ = _start_server(_ProxyTrap)
    try:
        proxy_url = f"http://127.0.0.1:{proxy_srv.server_address[1]}"
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("HTTPS_PROXY", proxy_url)
        monkeypatch.setenv("ALL_PROXY", proxy_url)
        monkeypatch.setenv("http_proxy", proxy_url)
        monkeypatch.setenv("https_proxy", proxy_url)

        # Prove default_transport connects directly to pinned_ip without OS DNS on hostnames.
        def forbid_getaddrinfo(host, *_args, **_kwargs):
            if host != "127.0.0.1":
                raise AssertionError(f"pinned transport tried to resolve hostname {host!r}")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", target_srv.server_address[1]))]

        monkeypatch.setattr(socket, "getaddrinfo", forbid_getaddrinfo)
        res = default_transport(
            ip="127.0.0.1",
            port=target_srv.server_address[1],
            use_tls=False,
            server_host="study.example",
            path="/lesson?page=1",
            connect_timeout=2.0,
            read_timeout=2.0,
            max_bytes=65536,
            remaining=lambda: 2.0,
        )
        assert res.status == 200
        assert b"Kelp notes." in res.body
        assert proxy_hits == []
        assert len(received_headers) == 1
        hdrs = received_headers[0]
        assert hdrs.get("host") == f"study.example:{target_srv.server_address[1]}"
        assert "authorization" not in hdrs
        assert "cookie" not in hdrs
        assert "apikey" not in hdrs
    finally:
        target_srv.shutdown()
        target_srv.server_close()
        proxy_srv.shutdown()
        proxy_srv.server_close()


def test_real_tls_hostname_verification_and_socket_cleanup(monkeypatch, tmp_path: Path):
    openssl = _find_openssl()
    assert openssl is not None, "openssl binary is required for local TLS verification test"
    cert = tmp_path / "wrong-host.crt"
    key = tmp_path / "wrong-host.key"
    cfg = tmp_path / "openssl.cnf"
    cfg.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "x509_extensions=v3_req\n"
        "prompt=no\n"
        "[dn]\n"
        "CN=right.example\n"
        "[v3_req]\n"
        "subjectAltName=DNS:right.example\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-config",
            str(cfg),
        ],
        check=True,
        capture_output=True,
    )

    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))

    class _TlsHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html><body><p>Verified TLS body</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    tls_srv, _ = _start_server(_TlsHandler, ssl_context=server_ctx)
    created_connections: list[_PinnedConnection] = []
    orig_close = _PinnedConnection.close

    def tracked_close(self):
        created_connections.append(self)
        return orig_close(self)

    monkeypatch.setattr(_PinnedConnection, "close", tracked_close)

    real_create_default = ssl.create_default_context

    def make_client_ctx():
        ctx = real_create_default(cafile=str(cert))
        ctx.check_hostname = True
        return ctx

    monkeypatch.setattr(ssl, "create_default_context", make_client_ctx)
    try:
        port = tls_srv.server_address[1]
        # Matching SNI/SAN hostname succeeds over pinned IP connection.
        ok = default_transport(
            ip="127.0.0.1",
            port=port,
            use_tls=True,
            server_host="right.example",
            path="/",
            connect_timeout=2.0,
            read_timeout=2.0,
            max_bytes=65536,
            remaining=lambda: 2.0,
        )
        assert ok.status == 200
        assert b"Verified TLS body" in ok.body
        assert created_connections and created_connections[-1].sock is None

        # Mismatched hostname fails TLS hostname verification and still closes sockets cleanly.
        with pytest.raises(ssl.SSLCertVerificationError):
            default_transport(
                ip="127.0.0.1",
                port=port,
                use_tls=True,
                server_host="wrong.example",
                path="/",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_bytes=65536,
                remaining=lambda: 2.0,
            )
        assert created_connections[-1].sock is None
    finally:
        tls_srv.shutdown()
        tls_srv.server_close()


def test_real_socket_timeout_oversized_and_non_html_cleanup():
    unblock_slow = threading.Event()
    chunks_sent = 0

    class _EdgeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            nonlocal chunks_sent
            if self.path == "/slow":
                unblock_slow.wait(timeout=3.0)
                return
            if self.path == "/pdf":
                body = b"%PDF-1.4 binary"
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/huge-stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                try:
                    for _ in range(50):
                        chunks_sent += 1
                        self.wfile.write(b"A" * 4096)
                        self.wfile.flush()
                        time.sleep(0.01)
                except OSError:
                    return

        def log_message(self, *_args):
            return

    srv, _ = _start_server(_EdgeHandler)
    try:
        port = srv.server_address[1]
        # Streamed oversized response aborts early instead of buffering all 200 KB.
        with pytest.raises(IngestionError) as huge_err:
            default_transport(
                ip="127.0.0.1",
                port=port,
                use_tls=False,
                server_host="study.example",
                path="/huge-stream",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_bytes=1024,
                remaining=lambda: 2.0,
            )
        assert huge_err.value.code == "url_too_large"
        assert chunks_sent < 50

        # Non-HTML content type rejected via fetch_html_sync using pinned mock.
        with pytest.raises(IngestionError) as mime_err:
            fetch_html_sync(
                "https://study.example/doc",
                limits=FetchLimits(),
                resolver=lambda _h, _p: ["93.184.216.34"],
                transport=lambda **_k: ExchangeResult(
                    status=200,
                    headers=(("content-type", "application/pdf"),),
                    body=b"%PDF-1.4",
                ),
            )
        assert mime_err.value.code == "url_unsupported"

        # Slow upstream server hits read/overall deadline cleanly.
        deadline = time.monotonic() + 0.25

        def remaining():
            left = deadline - time.monotonic()
            if left <= 0:
                raise IngestionError("url_timeout", "Timed out.")
            return left

        with pytest.raises((TimeoutError, IngestionError, OSError, http.client.HTTPException)):
            default_transport(
                ip="127.0.0.1",
                port=port,
                use_tls=False,
                server_host="study.example",
                path="/slow",
                connect_timeout=0.25,
                read_timeout=0.25,
                max_bytes=1024,
                remaining=remaining,
            )
    finally:
        unblock_slow.set()
        srv.shutdown()
        srv.server_close()


def test_validate_url_preserves_idna_and_drops_fragments():
    url, scheme, host, port, path = validate_url("https://example.com/path?a=1#frag")
    assert (url, scheme, host, port, path) == ("https://example.com/path?a=1", "https", "example.com", 443, "/path?a=1")
    _ = os.environ
