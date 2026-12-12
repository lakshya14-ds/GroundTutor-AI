"""Acceptance gate 4: the fetch policy blocks unsafe destinations and bounds work.

All resolution and transport is faked: no test here touches the network, and
every rejection asserts the transport was never reached.
"""

import http.client
import socket
import time
from contextlib import suppress
from threading import Event, Thread

import pytest

from app.ingestion.fetch import (
    ExchangeResult,
    FetchLimits,
    fetch_html,
    fetch_html_sync,
    validate_ip_literal,
)
from app.ingestion.models import PASTE_FALLBACK, IngestionError

PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"
HTML_BODY = b"<html><body><article><p>Fixture article.</p></article></body></html>"


def html_exchange(body=HTML_BODY, status=200, extra=()):
    headers = (
        ("content-type", "text/html; charset=utf-8"),
        ("content-length", str(len(body))),
        *extra,
    )
    return ExchangeResult(status=status, headers=headers, body=body)


class FakeTransport:
    """Recording transport serving a script of responses or errors."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def resolver_for(mapping):
    calls = []

    def resolve(host, port):
        calls.append((host, port))
        return list(mapping(host, port))

    resolve.calls = calls
    return resolve


def public_resolver(host, port):
    assert port in (80, 443)
    return [PUBLIC_V4]


def test_success_uses_validated_ip_with_original_host_for_tls_and_path():
    transport = FakeTransport([html_exchange()])
    page = fetch_html_sync(
        "https://example.org/study?topic=photo#section",
        resolver=public_resolver,
        transport=transport,
    )
    assert transport.calls and len(transport.calls) == 1
    call = transport.calls[0]
    assert call["ip"] == PUBLIC_V4
    assert call["port"] == 443
    assert call["use_tls"] is True
    assert call["server_host"] == "example.org"
    assert call["path"] == "/study?topic=photo"
    assert page.final_url == "https://example.org/study?topic=photo"
    assert page.source_url == page.final_url
    assert page.status == 200
    assert page.content_type == "text/html"
    assert page.html == HTML_BODY


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/file",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/plain,hi",
        "https://user:secret@example.org/",
        "https://user@example.org/",
        "https://example.org:8443/",
        "http://example.org:81/",
        "https://example.org:abc/",
        "not a url",
        "",
    ],
)
def test_disallowed_schemes_credentials_and_ports_never_reach_transport(url):
    transport = FakeTransport([html_exchange()])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(url, resolver=public_resolver, transport=transport)
    assert error.value.code == "url_rejected"
    assert PASTE_FALLBACK in str(error.value)
    assert transport.calls == []


@pytest.mark.parametrize("url", ["https://example.org:443/", "http://example.org:80/"])
def test_explicit_default_ports_are_allowed(url):
    transport = FakeTransport([html_exchange()])
    fetch_html_sync(url, resolver=public_resolver, transport=transport)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "literal",
    [
        "10.0.0.1",
        "127.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "224.0.0.1",
        "0.0.0.0",
        "192.0.2.1",
        "203.0.113.9",
        "::1",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "::",
        "2001:db8::1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "not-an-ip",
    ],
)
def test_prohibited_ip_literals_are_rejected(literal):
    with pytest.raises(IngestionError) as error:
        validate_ip_literal(literal)
    assert error.value.code == "url_rejected"


@pytest.mark.parametrize("literal", [PUBLIC_V4, PUBLIC_V6, "::ffff:93.184.216.34"])
def test_public_ip_literals_are_accepted(literal):
    assert validate_ip_literal(literal)


@pytest.mark.parametrize(
    "url,expected_ip",
    [
        ("http://93.184.216.34/article", PUBLIC_V4),
        ("https://[2606:2800:220:1:248:1893:25c8:1946]/", PUBLIC_V6),
    ],
)
def test_public_literal_hosts_connect_without_dns(url, expected_ip):
    def fail_dns(host, port):
        raise AssertionError("literal hosts must not consult the resolver")

    transport = FakeTransport([html_exchange()])
    fetch_html_sync(url, resolver=fail_dns, transport=transport)
    assert transport.calls[0]["ip"] == expected_ip


@pytest.mark.parametrize("literal", ["http://127.0.0.1/", "http://169.254.169.254/", "http://[::1]/"])
def test_prohibited_literal_hosts_never_reach_transport(literal):
    transport = FakeTransport([html_exchange()])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(literal, resolver=public_resolver, transport=transport)
    assert error.value.code == "url_rejected"
    assert transport.calls == []


def test_mixed_dns_answers_are_rejected_without_connecting():
    transport = FakeTransport([html_exchange()])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            resolver=lambda host, port: [PUBLIC_V4, "10.0.0.1"],
            transport=transport,
        )
    assert error.value.code == "url_rejected"
    assert transport.calls == []


def test_private_only_dns_answers_are_rejected_without_connecting():
    transport = FakeTransport([html_exchange()])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            resolver=lambda host, port: [PUBLIC_V6, "::ffff:192.168.0.1"],
            transport=transport,
        )
    assert error.value.code == "url_rejected"
    assert transport.calls == []


@pytest.mark.parametrize("failure", [[], socket.gaierror("no such host")])
def test_unresolvable_hosts_fail_closed(failure):
    transport = FakeTransport([html_exchange()])

    def resolve(host, port):
        if isinstance(failure, Exception):
            raise failure
        return failure

    with pytest.raises(IngestionError) as error:
        fetch_html_sync("https://example.org/", resolver=resolve, transport=transport)
    assert error.value.code == "url_upstream"
    assert transport.calls == []


def test_relative_redirect_is_followed_and_revalidated():
    transport = FakeTransport(
        [
            ExchangeResult(status=302, headers=(("location", "/final?x=1"),), body=b""),
            html_exchange(),
        ]
    )
    resolver = resolver_for(lambda host, port: [PUBLIC_V4])
    page = fetch_html_sync("http://example.org/start", resolver=resolver, transport=transport)
    assert len(transport.calls) == 2
    assert transport.calls[1]["path"] == "/final?x=1"
    assert transport.calls[1]["ip"] == PUBLIC_V4
    assert page.final_url == "http://example.org/final?x=1"
    assert page.source_url == "http://example.org/start"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_to_private_destination_is_blocked(status):
    transport = FakeTransport(
        [ExchangeResult(status=status, headers=(("location", "http://10.0.0.1/"),), body=b"")]
    )
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/", resolver=public_resolver, transport=transport
        )
    assert error.value.code == "url_rejected"
    assert len(transport.calls) == 1


def test_redirect_chain_rechecks_dns_at_every_hop():
    transport = FakeTransport(
        [
            ExchangeResult(
                status=302, headers=(("location", "https://other.example/next"),), body=b""
            ),
            html_exchange(),
        ]
    )
    resolver = resolver_for(lambda host, port: [PUBLIC_V4])
    page = fetch_html_sync("https://example.org/", resolver=resolver, transport=transport)
    assert [host for host, _ in resolver.calls] == ["example.org", "other.example"]
    assert page.final_url == "https://other.example/next"


def test_redirect_without_location_is_upstream_failure():
    transport = FakeTransport([ExchangeResult(status=302, headers=(), body=b"")])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/", resolver=public_resolver, transport=transport
        )
    assert error.value.code == "url_upstream"


def test_malformed_redirect_returns_paste_fallback():
    transport = FakeTransport([ExchangeResult(302, (("location", "https://["),), b"")])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync("https://example.org/", resolver=public_resolver, transport=transport)
    assert error.value.code == "url_upstream"
    assert PASTE_FALLBACK in error.value.public_message
    assert len(transport.calls) == 1


def test_redirect_cap_is_enforced():
    hops = [ExchangeResult(status=302, headers=(("location", "/loop"),), body=b"")] * 3
    transport = FakeTransport(hops)
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            limits=FetchLimits(max_redirects=1),
            resolver=public_resolver,
            transport=transport,
        )
    assert error.value.code == "url_timeout"
    assert "redirected too many times" in str(error.value)
    assert len(transport.calls) == 2


def test_expired_deadline_never_touches_dns_or_transport():
    ticks = iter([0.0, 100.0])
    transport = FakeTransport([html_exchange()])
    resolve_calls = []

    def resolve(host, port):
        resolve_calls.append((host, port))
        return [PUBLIC_V4]

    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            resolver=resolve,
            transport=transport,
            clock=lambda: next(ticks),
        )
    assert error.value.code == "url_timeout"
    assert resolve_calls == []
    assert transport.calls == []


def test_expired_deadline_after_dns_never_connects():
    ticks = iter([0.0, 0.25, 2.0])
    transport = FakeTransport([html_exchange()])
    with pytest.raises(IngestionError, match="took too long"):
        fetch_html_sync(
            "https://example.org/",
            limits=FetchLimits(overall_deadline_s=1),
            resolver=public_resolver,
            transport=transport,
            clock=lambda: next(ticks),
        )
    assert transport.calls == []


def test_successful_exchange_after_deadline_is_rejected():
    ticks = iter([0.0, 0.25, 0.5, 2.0])
    transport = FakeTransport([html_exchange()])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            limits=FetchLimits(overall_deadline_s=1),
            resolver=public_resolver,
            transport=transport,
            clock=lambda: next(ticks),
        )
    assert error.value.code == "url_timeout"
    assert transport.calls[0]["connect_timeout"] == 0.5
    assert transport.calls[0]["read_timeout"] == 0.5


def test_socket_deadline_unblocks_and_closes_incomplete_response(monkeypatch):
    client, peer = socket.socketpair()
    with client, peer:
        monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: client)
        peer.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
            b"Connection: close\r\nContent-Length: 100\r\n\r\n<p>partial"
        )

        stopped = Event()

        def send_incrementally():
            with suppress(OSError):
                for _ in range(40):
                    if stopped.wait(0.05):
                        return
                    peer.sendall(b"x")

        sender = Thread(target=send_incrementally)
        sender.start()
        try:
            started = time.monotonic()
            with pytest.raises(IngestionError) as error:
                fetch_html_sync(
                    "http://example.org/",
                    limits=FetchLimits(overall_deadline_s=0.25, read_timeout_s=3),
                    resolver=public_resolver,
                )
        finally:
            stopped.set()
            sender.join()
        assert error.value.code == "url_timeout"
        assert time.monotonic() - started < 1.5
        assert client.fileno() == -1


def test_oversized_bodies_and_declared_lengths_are_rejected():
    big = b"x" * 129
    transport = FakeTransport([html_exchange(body=big)])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            limits=FetchLimits(max_response_bytes=128),
            resolver=public_resolver,
            transport=transport,
        )
    assert error.value.code == "url_too_large"

    lying = ExchangeResult(
        status=200,
        headers=(("content-type", "text/html"), ("content-length", "1000000")),
        body=b"<p>tiny</p>",
    )
    transport = FakeTransport([lying])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            limits=FetchLimits(max_response_bytes=128),
            resolver=public_resolver,
            transport=transport,
        )
    assert error.value.code == "url_too_large"


@pytest.mark.parametrize(
    "headers",
    [
        (("content-type", "text/plain"),),
        (("content-type", "application/pdf"),),
        (),
        (("content-type", "text/html"), ("content-encoding", "gzip")),
    ],
)
def test_unsupported_content_is_rejected_with_fallback(headers):
    transport = FakeTransport([ExchangeResult(status=200, headers=headers, body=b"data")])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/", resolver=public_resolver, transport=transport
        )
    assert error.value.code == "url_unsupported"
    assert PASTE_FALLBACK in str(error.value)


@pytest.mark.parametrize(
    "headers",
    [
        (("content-type", "application/xhtml+xml"),),
        (("content-type", "Text/HTML; charset=utf-8"),),
    ],
)
def test_supported_html_variants_are_accepted(headers):
    transport = FakeTransport(
        [ExchangeResult(status=200, headers=headers, body=b"<p>ok</p>")]
    )
    page = fetch_html_sync(
        "https://example.org/", resolver=public_resolver, transport=transport
    )
    assert page.html == b"<p>ok</p>"


@pytest.mark.parametrize("status", [400, 404, 500, 503])
def test_error_statuses_are_upstream_failures(status):
    transport = FakeTransport([ExchangeResult(status=status, headers=(), body=b"nope")])
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/", resolver=public_resolver, transport=transport
        )
    assert error.value.code == "url_upstream"
    assert PASTE_FALLBACK in str(error.value)


def test_transport_failures_map_to_typed_errors():
    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            resolver=public_resolver,
            transport=FakeTransport([TimeoutError()]),
        )
    assert error.value.code == "url_timeout"

    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            resolver=public_resolver,
            transport=FakeTransport([ConnectionError("down")]),
        )
    assert error.value.code == "url_upstream"

    with pytest.raises(IngestionError) as error:
        fetch_html_sync(
            "https://example.org/",
            resolver=public_resolver,
            transport=FakeTransport([http.client.RemoteDisconnected()]),
        )
    assert error.value.code == "url_upstream"


def test_fetch_limits_reject_nonsense():
    with pytest.raises(ValueError):
        FetchLimits(max_redirects=-1)
    with pytest.raises(ValueError):
        FetchLimits(overall_deadline_s=0)
    with pytest.raises(ValueError):
        FetchLimits(max_response_bytes=0)


def test_async_fetch_maps_deadline_expiry_to_timeout(monkeypatch):
    import asyncio

    async def expired(awaitable, **kwargs):
        awaitable.close()
        raise TimeoutError()

    monkeypatch.setattr("app.ingestion.fetch.asyncio.wait_for", expired)
    with pytest.raises(IngestionError) as error:
        asyncio.run(fetch_html("https://example.org/"))
    assert error.value.code == "url_timeout"
