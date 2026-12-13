"""Security matrix section D (part 2): rate limits, isolation, proxy handling, and resets."""

from __future__ import annotations

import asyncio

import httpx
from fastapi import FastAPI, Request

from app.config import Settings
from app.limits import RateLimitConfig, RateLimiter, RateLimitRule, extract_client_ip
from app.main import create_app
from tests.fake_supabase import (
    FakeStore,
    install_scripted_providers,
    wire_fake_supabase,
)


class _MonotonicFakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


def test_rate_limiter_boundary_reset_cross_user_isolation_and_eviction():
    clock = _MonotonicFakeClock()
    cfg = RateLimitConfig(
        enabled=True,
        max_keys=4,
        rules={"tight": RateLimitRule(window_s=60.0, user_limit=2, ip_limit=3)},
    )
    limiter = RateLimiter(cfg, clock=clock)

    # User A uses 2 allowed requests on shared IP.
    assert limiter.check_and_record("tight", user_key="user-a", ip_key="203.0.113.10") is None
    assert limiter.check_and_record("tight", user_key="user-a", ip_key="203.0.113.10") is None
    # User A's 3rd request is blocked (429) WITHOUT incrementing the shared IP's counter!
    retry = limiter.check_and_record("tight", user_key="user-a", ip_key="203.0.113.10")
    assert retry == 60
    assert limiter.check_and_record("tight", user_key="user-a", ip_key="203.0.113.10") == 60
    # User B on the exact same shared IP still gets their allowance (1 remaining under ip_limit=3).
    assert limiter.check_and_record("tight", user_key="user-b", ip_key="203.0.113.10") is None
    # User C on same IP now hits ip_limit=3!
    assert limiter.check_and_record("tight", user_key="user-c", ip_key="203.0.113.10") == 60

    # Advancing clock past window resets limits cleanly and retry succeeds.
    clock.advance(61.0)
    assert limiter.check_and_record("tight", user_key="user-a", ip_key="203.0.113.10") is None

    # Flooding new users evicts LRU keys without growing past max_keys=4.
    for i in range(20):
        limiter.check_and_record("tight", user_key=f"flood-{i}", ip_key=f"198.51.100.{i}")
    assert len(limiter._buckets) <= 4


def test_extract_client_ip_ignores_spoofed_headers_unless_trusted_proxy_hop():
    app = FastAPI()

    def make_req(client_ip: str, headers: list[tuple[bytes, bytes]]) -> Request:
        scope = {
            "type": "http",
            "app": app,
            "method": "GET",
            "path": "/health",
            "headers": headers,
            "client": (client_ip, 12345),
        }
        return Request(scope)

    spoofed = make_req(
        "93.184.216.34",
        [
            (b"x-forwarded-for", b"1.2.3.4"),
            (b"cf-connecting-ip", b"5.6.7.8"),
        ],
    )
    # Untrusted env -> always direct peer IP.
    assert extract_client_ip(spoofed, trust_proxy_headers=False) == "93.184.216.34"
    # Even when trust_proxy_headers=True, non-proxy direct peer (incl. TEST-NET) cannot spoof headers!
    assert extract_client_ip(spoofed, trust_proxy_headers=True) == "93.184.216.34"
    testnet = make_req("198.51.100.5", [(b"cf-connecting-ip", b"5.6.7.8")])
    assert extract_client_ip(testnet, trust_proxy_headers=True) == "198.51.100.5"

    # Private proxy hop (e.g., Render internal proxy -> uvicorn) honors trusted edge headers.
    proxied = make_req(
        "10.0.1.4",
        [(b"x-forwarded-for", b"203.0.113.99, 10.0.1.4")],
    )
    assert extract_client_ip(proxied, trust_proxy_headers=True) == "203.0.113.99"

    cf_proxied = make_req(
        "127.0.0.1",
        [
            (b"cf-connecting-ip", b"203.0.113.77"),
            (b"x-forwarded-for", b"1.1.1.1"),
        ],
    )
    assert extract_client_ip(cf_proxied, trust_proxy_headers=True) == "203.0.113.77"


def test_http_endpoints_enforce_rate_limits_reset_and_do_not_cross_interfere(monkeypatch):
    clock = _MonotonicFakeClock()
    store = FakeStore()
    user_a = store.add_user(token="rl-token-a")
    user_b = store.add_user(token="rl-token-b")
    install_scripted_providers(monkeypatch)

    rules = {
        "documents_write": RateLimitRule(window_s=60.0, user_limit=2, ip_limit=10),
        "tutor_llm": RateLimitRule(window_s=60.0, user_limit=2, ip_limit=10),
        "public_config": RateLimitRule(window_s=60.0, user_limit=None, ip_limit=3),
        "auth_failures": RateLimitRule(window_s=60.0, user_limit=None, ip_limit=2),
    }
    limiter = RateLimiter(RateLimitConfig(enabled=True, rules=rules), clock=clock)

    async def scenario():
        app = create_app(
            Settings(
                supabase_url="https://supabase.test",
                supabase_publishable_key="pub-key",
                trust_proxy_headers=False,
            ),
            rate_limiter=limiter,
        )
        wire_fake_supabase(monkeypatch, app, store)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            hdr_a = {"Authorization": f"Bearer {user_a.token}"}
            hdr_b = {"Authorization": f"Bearer {user_b.token}"}

            # Spoofed X-Forwarded-For does NOT bypass public_config IP limit when trust_proxy_headers=False.
            for idx in range(3):
                ok = await client.get("/auth/config", headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"})
                assert ok.status_code == 200
            capped = await client.get("/auth/config", headers={"X-Forwarded-For": "198.51.100.99"})
            assert capped.status_code == 429
            assert int(capped.headers["retry-after"]) >= 1
            assert capped.json()["detail"]["code"] == "rate_limited"

            # Per-user documents_write boundary: A hits 429 on 3rd POST; B still succeeds.
            for idx in range(2):
                r = await client.post(
                    "/documents",
                    headers=hdr_a,
                    json={"kind": "text", "title": f"A{idx}", "text": "Kelp note."},
                )
                assert r.status_code == 201
            a_burst = await client.post(
                "/documents",
                headers=hdr_a,
                json={"kind": "text", "title": "A-burst", "text": "Kelp note."},
            )
            assert a_burst.status_code == 429 and int(a_burst.headers["retry-after"]) >= 1

            b_ok = await client.post(
                "/documents",
                headers=hdr_b,
                json={"kind": "text", "title": "B0", "text": "Kelp note."},
            )
            assert b_ok.status_code == 201

            # Auth failures cap brute-force invalid tokens with 429 after 2 misses, then recover on window reset.
            assert (await client.get("/documents", headers={"Authorization": "Bearer wrong-1"})).status_code == 401
            assert (await client.get("/documents", headers={"Authorization": "Bearer wrong-2"})).status_code == 401
            auth_429 = await client.get("/documents", headers={"Authorization": "Bearer wrong-3"})
            assert auth_429.status_code == 429 and auth_429.json()["detail"]["code"] == "rate_limited"

            # Window resets cleanly after 61 seconds.
            clock.advance(61.0)
            assert (await client.get("/auth/config")).status_code == 200
            assert (
                await client.post(
                    "/documents",
                    headers=hdr_a,
                    json={"kind": "text", "title": "A-after-reset", "text": "Kelp note."},
                )
            ).status_code == 201

    asyncio.run(scenario())
