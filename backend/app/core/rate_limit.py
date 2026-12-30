"""Distributed Redis-backed & trusted-proxy-aware rate limiting + security headers middleware."""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# Atomic Redis sliding-window Lua script
_REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, 0, now_ms - window_ms)
local current = redis.call('ZCARD', key)
if current >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if oldest[2] then
        retry_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
    end
    return {0, math.ceil(retry_ms / 1000)}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, 0}
"""


class RateLimiterUnavailableError(RuntimeError):
    """Raised when Redis rate limiter backend is unavailable and fail-closed is enabled."""


class InMemorySlidingWindowRateLimiter:
    """Process-local sliding-window limiter (for local dev/testing only)."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(window_seconds - (now - q[0])))
                return False, retry_after
            q.append(now)
            if len(self._buckets) > 10000:
                stale = [k for k, v in self._buckets.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    del self._buckets[k]
            return True, 0

    def record_failure(self, key: str, limit: int, window_seconds: int = 300) -> tuple[bool, int]:
        return self.allow(key, limit, window_seconds)

    def check_blocked(self, key: str, limit: int, window_seconds: int = 300) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                return True, max(1, int(window_seconds - (now - q[0])))
            return False, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)


class RedisSlidingWindowRateLimiter:
    """Shared distributed rate limiter backed by Redis Lua script."""

    def __init__(self, redis_client) -> None:
        self._client = redis_client
        self._script = None

    def _run(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        member = f"{now_ms}:{uuid.uuid4().hex[:12]}"
        rkey = f"dv:rl:{key}"
        try:
            pipe = self._client.pipeline(transaction=True)
            pipe.zremrangebyscore(rkey, 0, now_ms - window_ms)
            pipe.zadd(rkey, {member: now_ms})
            pipe.zcard(rkey)
            pipe.zrange(rkey, 0, 0, withscores=True)
            pipe.pexpire(rkey, window_ms + 1000)
            results = pipe.execute()
            count = int(results[2])
            if count > limit:
                # Roll back the tentative member so blocked attempts don't extend lockout unfairly
                self._client.zrem(rkey, member)
                oldest = results[3]
                retry_ms = window_ms
                if oldest:
                    retry_ms = max(1000, window_ms - (now_ms - int(oldest[0][1])))
                return False, int((retry_ms + 999) // 1000)
            return True, 0
        except Exception as exc:
            logger.error("Redis rate limiter error: %s", exc)
            raise RateLimiterUnavailableError("Rate limiter backend unavailable") from exc

    def allow(self, key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
        return self._run(key, limit, window_seconds)

    def record_failure(self, key: str, limit: int, window_seconds: int = 300) -> tuple[bool, int]:
        return self._run(key, limit, window_seconds)

    def check_blocked(self, key: str, limit: int, window_seconds: int = 300) -> tuple[bool, int]:
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        rkey = f"dv:rl:{key}"
        try:
            self._client.zremrangebyscore(rkey, 0, now_ms - window_ms)
            count = self._client.zcard(rkey)
            if count >= limit:
                oldest = self._client.zrange(rkey, 0, 0, withscores=True)
                if oldest:
                    retry_ms = max(1000, window_ms - (now_ms - int(oldest[0][1])))
                    return True, int((retry_ms + 999) // 1000)
                return True, window_seconds
            return False, 0
        except Exception as exc:
            logger.error("Redis rate limiter check error: %s", exc)
            raise RateLimiterUnavailableError("Rate limiter backend unavailable") from exc

    def reset(self, key: str) -> None:
        try:
            self._client.delete(f"dv:rl:{key}")
        except Exception:
            pass


_memory_limiter = InMemorySlidingWindowRateLimiter()
_redis_limiter_cache: RedisSlidingWindowRateLimiter | None = None
_redis_lock = threading.Lock()


def set_rate_limiter_client(redis_client) -> None:
    """Allow dependency injection of Redis client (used by tests with fakeredis)."""
    global _redis_limiter_cache
    with _redis_lock:
        _redis_limiter_cache = RedisSlidingWindowRateLimiter(redis_client) if redis_client is not None else None


def get_rate_limiter():
    global _redis_limiter_cache
    settings = get_settings()
    if settings.rate_limit_backend == "memory":
        return _memory_limiter

    if _redis_limiter_cache is not None:
        return _redis_limiter_cache

    if settings.redis_url:
        with _redis_lock:
            if _redis_limiter_cache is None:
                import redis

                client = redis.Redis.from_url(
                    settings.redis_url,
                    socket_timeout=2,
                    socket_connect_timeout=2,
                    decode_responses=True,
                )
                _redis_limiter_cache = RedisSlidingWindowRateLimiter(client)
        return _redis_limiter_cache

    if settings.rate_limit_backend == "redis":
        raise RateLimiterUnavailableError("RATE_LIMIT_BACKEND=redis requires REDIS_URL")
    return _memory_limiter


def _parse_trusted_proxies() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    settings = get_settings()
    nets = []
    for raw in settings.trusted_proxy_cidr_list:
        try:
            nets.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid TRUSTED_PROXY_CIDRS entry: %s", raw)
    return nets


def _is_trusted_proxy(ip_str: str, trusted_nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    if not trusted_nets:
        return False
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        return any(ip_obj in net for net in trusted_nets)
    except ValueError:
        return False


def get_client_ip(request: Request) -> str:
    """Resolve client IP safely.

    NEVER trusts client-supplied X-Forwarded-For unless the immediate peer IP
    belongs to explicitly configured TRUSTED_PROXY_CIDRS. Walks right-to-left
    skipping trusted proxies to resist leftmost XFF spoofing.
    """
    peer_ip = request.client.host if request.client else "unknown"
    trusted_nets = _parse_trusted_proxies()
    if not trusted_nets or not _is_trusted_proxy(peer_ip, trusted_nets):
        return peer_ip

    forwarded = request.headers.get("x-forwarded-for", "")
    if not forwarded:
        return peer_ip

    chain = [p.strip() for p in forwarded.split(",") if p.strip()]
    # Walk from rightmost (added by our closest proxy) to leftmost
    for candidate in reversed(chain):
        if not _is_trusted_proxy(candidate, trusted_nets):
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                return peer_ip
    return chain[0] if chain else peer_ip


# Backward compatibility alias
_client_ip = get_client_ip
rate_limiter = _memory_limiter


def check_login_account_lockout(email: str) -> tuple[bool, int]:
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return False, 0
    limiter = get_rate_limiter()
    try:
        return limiter.check_blocked(f"login_fail:{email.lower().strip()}", settings.rate_limit_login_account_per_5min, 300)
    except RateLimiterUnavailableError:
        if settings.rate_limit_fail_closed and settings.app_env == "production":
            raise
        return False, 0


def record_login_failure(email: str) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    try:
        get_rate_limiter().record_failure(f"login_fail:{email.lower().strip()}", settings.rate_limit_login_account_per_5min, 300)
    except RateLimiterUnavailableError:
        pass


def reset_login_failures(email: str) -> None:
    try:
        get_rate_limiter().reset(f"login_fail:{email.lower().strip()}")
    except Exception:
        pass


class SecurityHeadersAndRateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        settings = get_settings()
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = request_id

        path = request.url.path
        if settings.rate_limit_enabled and not path.startswith("/health"):
            ip = get_client_ip(request)
            prefix = settings.api_v1_prefix
            if (
                path.startswith(f"{prefix}/auth/login")
                or path.startswith(f"{prefix}/auth/register")
                or path.startswith(f"{prefix}/auth/refresh")
                or path.startswith(f"{prefix}/auth/password-reset")
                or path.startswith(f"{prefix}/auth/verify-email")
                or (path.startswith(f"{prefix}/auth/api-keys") and request.method in ("POST", "DELETE"))
            ):
                bucket, limit = f"auth:{ip}", settings.rate_limit_auth_per_minute
            elif "/datasets/upload" in path:
                bucket, limit = f"upload:{ip}", settings.rate_limit_upload_per_minute
            elif path.startswith(f"{prefix}/share/"):
                bucket, limit = f"share:{ip}", settings.rate_limit_share_per_minute
            else:
                bucket, limit = f"default:{ip}", settings.rate_limit_default_per_minute

            try:
                allowed, retry_after = get_rate_limiter().allow(bucket, limit, 60)
            except RateLimiterUnavailableError:
                if settings.rate_limit_fail_closed and (settings.app_env == "production" or settings.rate_limit_backend == "redis"):
                    return JSONResponse(
                        status_code=503,
                        content={"detail": "Rate limiting service temporarily unavailable. Please retry shortly."},
                        headers={"Retry-After": "10", "X-Request-ID": request_id},
                    )
                allowed, retry_after = _memory_limiter.allow(bucket, limit, 60)

            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please retry shortly."},
                    headers={"Retry-After": str(retry_after), "X-Request-ID": request_id},
                )

        response = await call_next(request)

        # Security headers
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=(), payment=()"
        response.headers["X-XSS-Protection"] = "0"
        if path.startswith(settings.api_v1_prefix):
            response.headers["Cache-Control"] = "no-store"
        if settings.app_env == "production":
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
        return response
