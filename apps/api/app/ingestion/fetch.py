"""Bounded, SSRF-safe HTTP(S) fetcher for public source pages.

Security model: submitted URLs, redirect destinations, DNS answers, and HTML
are untrusted. Every hop re-validates the scheme, credentials, and port, then
resolves DNS and requires every returned address to be verifiably public.
Connections open only to a validated IP literal while TLS still verifies the
original hostname, so a preflight DNS check cannot be bypassed by a fresh
unchecked lookup. The default transport uses raw sockets with an isolated TLS
context: Supabase bearer tokens, API keys, cookies, and inherited proxy
routing never reach a source site, and page scripts, links, and subresources
are never fetched or executed.

Default limits (overridable per call, enforced, and tested):

- Schemes ``http``/``https`` only; default ports only (80/443, explicit or
  implied); no embedded credentials.
- DNS must return at least one address and every IPv4/IPv6 answer (including
  mapped IPv4) must be public; mixed results are rejected.
- At most ``MAX_REDIRECTS`` redirect hops; relative locations resolved
  against the current URL; each hop re-checked.
- Overall deadline ``OVERALL_DEADLINE_S`` plus connect/read socket timeouts.
- Hard response cap ``MAX_RESPONSE_BYTES``: declared lengths pre-checked,
  bodies streamed, reading stops at the cap.
- ``Accept-Encoding: identity`` is sent and any other content encoding is
  rejected; only HTML content types are accepted. Content rules apply to the
  final 2xx response only, never to redirect hops.
- Response line/header sizes inherit ``http.client``'s built-in limits.
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from threading import Timer
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from app.ingestion.models import PASTE_FALLBACK, IngestionError

DEFAULT_PORTS = {"http": 80, "https": 443}
ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 3
OVERALL_DEADLINE_S = 15.0
CONNECT_TIMEOUT_S = 5.0
READ_TIMEOUT_S = 10.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_HTML_BYTES = MAX_RESPONSE_BYTES
_READ_CHUNK = 65536
_USER_AGENT = "GroundTutorAI/1.0 (study import)"

_REJECTED_MESSAGE = f"Only public web pages can be imported. {PASTE_FALLBACK}"
_TIMEOUT_MESSAGE = f"This page took too long to respond. {PASTE_FALLBACK}"
_TOO_LARGE_MESSAGE = f"This page is too large to import. {PASTE_FALLBACK}"
_UNSUPPORTED_MESSAGE = f"This page isn't a readable article. {PASTE_FALLBACK}"
_UPSTREAM_MESSAGE = f"This page couldn't be reached. {PASTE_FALLBACK}"
_TOO_MANY_REDIRECTS_MESSAGE = f"This page redirected too many times. {PASTE_FALLBACK}"


@dataclass(frozen=True)
class FetchLimits:
    """Bounds for one fetch, including every redirect hop."""

    max_redirects: int = MAX_REDIRECTS
    overall_deadline_s: float = OVERALL_DEADLINE_S
    connect_timeout_s: float = CONNECT_TIMEOUT_S
    read_timeout_s: float = READ_TIMEOUT_S
    max_response_bytes: int = MAX_RESPONSE_BYTES

    def __post_init__(self) -> None:
        if self.max_redirects < 0:
            raise ValueError("max_redirects must be non-negative")
        for name in ("overall_deadline_s", "connect_timeout_s", "read_timeout_s"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.max_response_bytes < 1:
            raise ValueError("max_response_bytes must be positive")


@dataclass(frozen=True)
class FetchedPage:
    """One fetched HTML document with internal provenance.

    ``source_url`` is the submitted URL and ``final_url`` the URL after
    redirects, both without fragments. They may carry query strings, so callers
    must never log or echo them whole.
    """

    source_url: str
    final_url: str
    status: int
    content_type: str
    html: bytes


@dataclass(frozen=True)
class ExchangeResult:
    """One HTTP exchange against an already-validated destination."""

    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes


@dataclass(frozen=True)
class HopTarget:
    """A validated hop: connect to ``ip`` but speak ``host``."""

    url: str
    scheme: str
    host: str
    port: int
    use_tls: bool
    path: str
    ip: str


Resolver = Callable[[str, int], Sequence[str]]


class FetchTransport(Protocol):
    """HTTP exchange against the validated IP literal."""

    def __call__(
        self,
        *,
        ip: str,
        port: int,
        use_tls: bool,
        server_host: str,
        path: str,
        connect_timeout: float,
        read_timeout: float,
        max_bytes: int,
        remaining: Callable[[], float],
    ) -> ExchangeResult: ...


_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")


def validate_ip_literal(value: str) -> str:
    """Return ``value`` if it is a verifiably public IP literal.

    Rejects private, loopback, link-local, multicast, unspecified, reserved,
    NAT64, zone-scoped, and non-global addresses, checking embedded IPv4
    addresses in mapped, IPv4-compatible, 6to4, and Teredo IPv6 literals as
    well. Fails closed on anything unparseable.
    """
    raw = value.strip()
    if "%" in raw:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE) from None
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address in _NAT64_WELL_KNOWN or address in _NAT64_LOCAL:
            raise IngestionError("url_rejected", _REJECTED_MESSAGE)
        if address.ipv4_mapped is not None:
            candidates.append(address.ipv4_mapped)
        if address.sixtofour is not None:
            candidates.append(address.sixtofour)
        if address.teredo is not None:
            candidates.extend(address.teredo)
        if int(address) >> 32 == 0 and int(address) > 1:
            candidates.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    for candidate in candidates:
        if (
            candidate.is_private
            or candidate.is_loopback
            or candidate.is_link_local
            or candidate.is_multicast
            or candidate.is_unspecified
            or candidate.is_reserved
            or not candidate.is_global
        ):
            raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    return str(address)


def validate_url(raw_url: str) -> tuple[str, str, str, int, str]:
    """Validate one URL and return ``(url, scheme, host, port, path)``.

    Accepts HTTP(S) with default ports only and no credentials. The returned
    URL drops any fragment; the path keeps the query for the request line.
    """
    if not isinstance(raw_url, str):
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE) from None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    if parts.username is not None or parts.password is not None:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    try:
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE) from None
    if not host or "%" in host:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    default_port = DEFAULT_PORTS[scheme]
    if port is None:
        port = default_port
    elif port != default_port:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise IngestionError("url_rejected", _REJECTED_MESSAGE) from None
    if not ascii_host or any(char.isspace() or ord(char) < 32 for char in ascii_host):
        raise IngestionError("url_rejected", _REJECTED_MESSAGE)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    authority = f"[{ascii_host}]" if ":" in ascii_host else ascii_host
    url = f"{scheme}://{authority}"
    if port != default_port:
        url += f":{port}"
    url += path
    return url, scheme, ascii_host, port, path


def default_resolver(host: str, port: int) -> list[str]:
    """Resolve ``host`` to de-duplicated IP literals in DNS order."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def pin_destination(host: str, port: int, resolver: Resolver) -> str:
    """Return the single validated IP literal to connect to.

    Literal hosts are validated directly. Names must resolve to at least one
    address, and every returned address must be verifiably public: one
    prohibited address in a mixed answer rejects the whole host.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return validate_ip_literal(host)
    try:
        answers = list(resolver(host, port) or [])
    except IngestionError:
        raise
    except Exception:  # noqa: BLE001 - resolvers fail in arbitrary ways; fail closed
        raise IngestionError("url_upstream", _UPSTREAM_MESSAGE) from None
    if not answers:
        raise IngestionError("url_upstream", _UPSTREAM_MESSAGE)
    for answer in answers:
        validate_ip_literal(answer)
    return answers[0]


class _PinnedConnection(http.client.HTTPConnection):
    """HTTP(S) connection pinned to a validated IP with hostname TLS.

    The TCP socket opens to ``pinned_ip`` only; TLS (when enabled) verifies
    the original ``server_host`` via SNI and certificate hostname checks, and
    the Host header still names ``server_host``. No proxy environment is
    consulted.
    """

    def __init__(
        self,
        server_host: str,
        port: int,
        *,
        pinned_ip: str,
        use_tls: bool,
        connect_timeout: float,
        read_timeout: float,
        remaining: Callable[[], float],
    ) -> None:
        super().__init__(server_host, port, timeout=read_timeout)
        self._pinned_ip = pinned_ip
        self._use_tls = use_tls
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self._remaining = remaining
        self.deadline_timer: Timer | None = None
        self._tls_context = ssl.create_default_context() if use_tls else None

    def connect(self) -> None:
        sock = socket.create_connection(
            (self._pinned_ip, self.port), timeout=min(self._connect_timeout, self._remaining())
        )
        self.sock = sock
        if self._tls_context is not None:
            sock = self._tls_context.wrap_socket(
                sock, server_hostname=self.host, do_handshake_on_connect=False
            )
            self.sock = sock
        budget = self._remaining()
        sock.settimeout(min(self._read_timeout, budget))

        def interrupt_io() -> None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

        # A socket timeout alone can restart after each successful read.
        self.deadline_timer = Timer(budget, interrupt_io)
        self.deadline_timer.daemon = True
        self.deadline_timer.start()
        if isinstance(sock, ssl.SSLSocket):
            sock.do_handshake()


def default_transport(
    *,
    ip: str,
    port: int,
    use_tls: bool,
    server_host: str,
    path: str,
    connect_timeout: float,
    read_timeout: float,
    max_bytes: int,
    remaining: Callable[[], float],
) -> ExchangeResult:
    """Exchange one GET against the validated destination.

    Enforces transport-level bounds (timeouts, declared and streamed body
    caps); content rules (encoding, content type) are enforced by the fetch
    core on the final 2xx response so redirect hops stay exempt.
    """
    connection = _PinnedConnection(
        server_host,
        port,
        pinned_ip=ip,
        use_tls=use_tls,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        remaining=remaining,
    )
    response = None
    try:
        connection.request(
            "GET",
            path,
            headers={
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Encoding": "identity",
                "Connection": "close",
                "User-Agent": _USER_AGENT,
            },
        )
        response = connection.getresponse()
        headers = tuple((name.lower(), value) for name, value in response.getheaders())
        lookup = {name: value for name, value in headers}
        declared = lookup.get("content-length", "").strip()
        if declared:
            try:
                if int(declared) > max_bytes:
                    raise IngestionError("url_too_large", _TOO_LARGE_MESSAGE)
            except ValueError:
                pass
        body = bytearray()
        while len(body) <= max_bytes:
            remaining()
            chunk = response.read(min(_READ_CHUNK, max_bytes + 1 - len(body)))
            if not chunk:
                break
            body += chunk
        remaining()
        if len(body) > max_bytes:
            raise IngestionError("url_too_large", _TOO_LARGE_MESSAGE)
        return ExchangeResult(status=response.status, headers=headers, body=bytes(body))
    finally:
        if connection.deadline_timer is not None:
            connection.deadline_timer.cancel()
        if response is not None:
            response.close()
        connection.close()


def header_value(headers: Sequence[tuple[str, str]], name: str) -> str | None:
    """Return the first header value for ``name`` (case-insensitive)."""
    wanted = name.lower()
    for key, value in headers:
        if key.lower() == wanted:
            return value
    return None


def fetch_html_sync(
    raw_url: str,
    *,
    limits: FetchLimits | None = None,
    resolver: Resolver | None = None,
    transport: FetchTransport | None = None,
    clock: Callable[[], float] | None = None,
    _deadline: float | None = None,
) -> FetchedPage:
    """Fetch one HTML page through the validated redirect chain.

    ``resolver`` and ``transport`` are seams for deterministic offline tests;
    production callers use the socket-backed defaults.
    """
    effective = limits or FetchLimits()
    resolve = resolver or default_resolver
    exchange = transport or default_transport
    now = clock or time.monotonic
    source_url, _, _, _, _ = validate_url(raw_url)
    deadline = _deadline if _deadline is not None else now() + effective.overall_deadline_s

    def remaining() -> float:
        budget = deadline - now()
        if budget <= 0:
            raise IngestionError("url_timeout", _TIMEOUT_MESSAGE)
        return budget

    current_url = source_url
    hops = 0
    while True:
        remaining()
        url, scheme, host, port, path = validate_url(current_url)
        try:
            ip = pin_destination(host, port, resolve)
        except IngestionError:
            remaining()
            raise
        budget = remaining()
        try:
            result = exchange(
                ip=ip,
                port=port,
                use_tls=scheme == "https",
                server_host=host,
                path=path,
                connect_timeout=min(effective.connect_timeout_s, budget),
                read_timeout=min(effective.read_timeout_s, budget),
                max_bytes=effective.max_response_bytes,
                remaining=remaining,
            )
        except IngestionError:
            raise
        except TimeoutError:
            raise IngestionError("url_timeout", _TIMEOUT_MESSAGE) from None
        except (OSError, http.client.HTTPException, UnicodeError):
            remaining()
            raise IngestionError("url_upstream", _UPSTREAM_MESSAGE) from None
        remaining()
        if result.status in REDIRECT_STATUSES:
            if hops >= effective.max_redirects:
                raise IngestionError("url_timeout", _TOO_MANY_REDIRECTS_MESSAGE)
            location = (header_value(result.headers, "location") or "").strip()
            if not location:
                raise IngestionError("url_upstream", _UPSTREAM_MESSAGE)
            try:
                current_url = urljoin(url, location)
            except ValueError:
                raise IngestionError("url_upstream", _UPSTREAM_MESSAGE) from None
            hops += 1
            continue
        if not 200 <= result.status <= 299:
            raise IngestionError("url_upstream", _UPSTREAM_MESSAGE)
        encoding = (header_value(result.headers, "content-encoding") or "identity").strip()
        if encoding.lower() not in ("identity", ""):
            raise IngestionError("url_unsupported", _UNSUPPORTED_MESSAGE)
        content_type = (header_value(result.headers, "content-type") or "").split(";")[0]
        content_type = content_type.strip().lower()
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise IngestionError("url_unsupported", _UNSUPPORTED_MESSAGE)
        declared = (header_value(result.headers, "content-length") or "").strip()
        if declared:
            try:
                if int(declared) > effective.max_response_bytes:
                    raise IngestionError("url_too_large", _TOO_LARGE_MESSAGE)
            except ValueError:
                pass
        if len(result.body) > effective.max_response_bytes:
            raise IngestionError("url_too_large", _TOO_LARGE_MESSAGE)
        return FetchedPage(
            source_url=source_url,
            final_url=url,
            status=result.status,
            content_type=content_type,
            html=result.body,
        )


async def fetch_html(raw_url: str, *, limits: FetchLimits | None = None) -> FetchedPage:
    """Fetch one HTML page without blocking the event loop.

    The worker enforces the socket deadline independently of the async wait.
    Native DNS may return after cancellation, but an expired lookup cannot
    start an HTTP connection.
    """
    effective = limits or FetchLimits()
    deadline = time.monotonic() + effective.overall_deadline_s
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(fetch_html_sync, raw_url, limits=effective, _deadline=deadline),
            timeout=effective.overall_deadline_s,
        )
    except TimeoutError:
        raise IngestionError("url_timeout", _TIMEOUT_MESSAGE) from None
