"""Request-body limits and sliding-window per-identity/IP rate controls."""

from __future__ import annotations

import ipaddress
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.contracts import REQUEST_LIMIT

MonotonicClock = Callable[[], float]
_RATE_LIMIT_MESSAGE = "Too many requests. Wait a moment and try again."


class LimitRequestBody:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        detail = "Request body exceeds the upload limit"
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > REQUEST_LIMIT:
            await JSONResponse({"detail": detail}, status_code=413)(scope, receive, send)
            return

        received = 0

        async def read() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > REQUEST_LIMIT:
                raise HTTPException(413, detail)
            return message

        await self.app(scope, read, send)


@dataclass(frozen=True)
class RateLimitRule:
    """Sliding-window cap for a single bucket (per-user and/or per-IP)."""

    window_s: float = 60.0
    user_limit: int | None = None
    ip_limit: int | None = None


def default_rate_limit_rules() -> dict[str, RateLimitRule]:
    """Practical production limits protecting expensive and upload endpoints."""
    return {
        "documents_write": RateLimitRule(window_s=60.0, user_limit=15, ip_limit=60),
        "documents_prepare": RateLimitRule(window_s=60.0, user_limit=10, ip_limit=40),
        "tutor_llm": RateLimitRule(window_s=60.0, user_limit=30, ip_limit=120),
        "transcribe": RateLimitRule(window_s=60.0, user_limit=15, ip_limit=60),
        "media_read": RateLimitRule(window_s=60.0, user_limit=60, ip_limit=240),
        "review_write": RateLimitRule(window_s=60.0, user_limit=60, ip_limit=240),
        "public_config": RateLimitRule(window_s=60.0, user_limit=None, ip_limit=120),
        "auth_failures": RateLimitRule(window_s=60.0, user_limit=None, ip_limit=30),
    }


@dataclass(frozen=True)
class RateLimitConfig:
    """Configuration for the in-process sliding-window rate limiter."""

    enabled: bool = True
    max_keys: int = 10_000
    rules: dict[str, RateLimitRule] = field(default_factory=default_rate_limit_rules)


def _valid_ip(raw: str) -> str | None:
    candidate = raw.strip()
    if not candidate or "%" in candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


_TRUSTED_PROXY_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _is_proxy_hop(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return any(addr in net for net in _TRUSTED_PROXY_NETS)


def extract_client_ip(request: Request, *, trust_proxy_headers: bool) -> str:
    """Resolve caller IP safely without trusting spoofed forwarding headers."""
    direct_host = request.client.host if request.client and request.client.host else "unknown"
    direct_ip = _valid_ip(direct_host) or direct_host
    if not trust_proxy_headers:
        return direct_ip
    if direct_ip != "unknown" and not _is_proxy_hop(direct_ip):
        return direct_ip

    for header in ("cf-connecting-ip", "true-client-ip"):
        value = request.headers.get(header)
        if value:
            parsed = _valid_ip(value)
            if parsed is not None:
                return parsed

    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        hops = [_valid_ip(part) for part in forwarded.split(",")]
        valid_hops = [hop for hop in hops if hop is not None]
        for hop in reversed(valid_hops):
            if not _is_proxy_hop(hop):
                return hop
        if valid_hops:
            return valid_hops[0]
    return direct_ip


class RateLimiter:
    """Bounded, thread-safe, clock-injectable sliding-window rate limiter."""

    def __init__(
        self,
        config: RateLimitConfig | None = None,
        *,
        clock: MonotonicClock | None = None,
    ) -> None:
        self.config = config or RateLimitConfig()
        self.clock = clock or time.monotonic
        self._lock = Lock()
        self._buckets: OrderedDict[tuple[str, str, str], deque[float]] = OrderedDict()

    def _prune(self, hits: deque[float], cutoff: float) -> None:
        while hits and hits[0] <= cutoff:
            hits.popleft()

    def _ensure_capacity(self, key: tuple[str, str, str], now: float, window_s: float) -> None:
        if key in self._buckets or len(self._buckets) < self.config.max_keys:
            return
        cutoff = now - window_s
        stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            del self._buckets[k]
        while len(self._buckets) >= self.config.max_keys:
            self._buckets.popitem(last=False)

    def _retry_after(self, hits: deque[float], now: float, window_s: float) -> int:
        if not hits:
            return 1
        remaining = max(0.0, hits[0] + window_s - now)
        return max(1, math.ceil(remaining))

    def check_and_record(
        self,
        bucket: str,
        *,
        user_key: str | None = None,
        ip_key: str | None = None,
    ) -> int | None:
        """Return None if allowed (recording the hit), else Retry-After seconds.

        Both user and IP caps are validated before any hit is recorded so one
        rate-limited user never consumes a shared IP's remaining allowance.
        """
        if not self.config.enabled:
            return None
        rule = self.config.rules.get(bucket)
        if rule is None:
            return None

        now = self.clock()
        cutoff = now - rule.window_s
        checks: list[tuple[tuple[str, str, str], int]] = []
        if user_key is not None and rule.user_limit is not None:
            checks.append((("user", bucket, user_key), rule.user_limit))
        if ip_key is not None and rule.ip_limit is not None:
            checks.append((("ip", bucket, ip_key), rule.ip_limit))

        with self._lock:
            for key, limit in checks:
                hits = self._buckets.get(key)
                if hits is not None:
                    self._prune(hits, cutoff)
                    if not hits:
                        del self._buckets[key]
                        hits = None
                    else:
                        self._buckets.move_to_end(key)
                if hits is not None and len(hits) >= limit:
                    return self._retry_after(hits, now, rule.window_s)

            for key, _limit in checks:
                self._ensure_capacity(key, now, rule.window_s)
                hits = self._buckets.get(key)
                if hits is None:
                    hits = deque()
                    self._buckets[key] = hits
                else:
                    self._buckets.move_to_end(key)
                hits.append(now)
        return None

    def is_limited(
        self,
        bucket: str,
        *,
        user_key: str | None = None,
        ip_key: str | None = None,
    ) -> int | None:
        """Check whether a bucket is already saturated without recording a hit."""
        if not self.config.enabled:
            return None
        rule = self.config.rules.get(bucket)
        if rule is None:
            return None
        now = self.clock()
        cutoff = now - rule.window_s
        checks: list[tuple[tuple[str, str, str], int]] = []
        if user_key is not None and rule.user_limit is not None:
            checks.append((("user", bucket, user_key), rule.user_limit))
        if ip_key is not None and rule.ip_limit is not None:
            checks.append((("ip", bucket, ip_key), rule.ip_limit))
        with self._lock:
            for key, limit in checks:
                hits = self._buckets.get(key)
                if hits is None:
                    continue
                self._prune(hits, cutoff)
                if not hits:
                    del self._buckets[key]
                    continue
                if len(hits) >= limit:
                    return self._retry_after(hits, now, rule.window_s)
        return None


def rate_limit_exception(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail={"code": "rate_limited", "message": _RATE_LIMIT_MESSAGE},
        headers={"Retry-After": str(retry_after)},
    )


def enforce_rate_limit(
    request: Request,
    bucket: str,
    *,
    user_id: str | None = None,
) -> None:
    """Enforce per-identity and/or per-IP rate limits for one request."""
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    settings = getattr(request.app.state, "settings", None)
    trust_proxy = bool(getattr(settings, "trust_proxy_headers", False))
    ip_key = extract_client_ip(request, trust_proxy_headers=trust_proxy)
    retry_after = limiter.check_and_record(bucket, user_key=user_id, ip_key=ip_key)
    if retry_after is not None:
        raise rate_limit_exception(retry_after)
