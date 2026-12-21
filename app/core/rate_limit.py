"""Redis sliding-window rate limiter middleware using an atomic Lua ZSET script."""

import logging
import math
import re
import time
from uuid import uuid4

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.config import settings
from app.core.errors import error_response
from app.core.redis import get_redis_client, rate_limit_key
from app.core.security import decode_access_token

logger = logging.getLogger(__name__)

_WINDOW_SECONDS = 60
_WINDOW_MS = _WINDOW_SECONDS * 1000

_LOCATION_PATH_RE = re.compile(r"^/api/riders/[^/]+/location$")

_EXEMPT_EXACT_PATHS = frozenset(
    {
        "/health",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/payments/webhook",
    }
)
_EXEMPT_PREFIXES = ("/api/eval/", "/docs/", "/redoc/")

# Atomic sliding-window counter:
#   KEYS[1] = rl:{scope}:{actor_id}
#   ARGV[1] = now_ms
#   ARGV[2] = window_ms
#   ARGV[3] = limit
#   ARGV[4] = unique_member
# Returns {allowed (1|0), current_count, retry_after_seconds}.
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local count = redis.call('ZCARD', key)

if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if #oldest >= 2 then
        retry_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
    end
    return {0, count, math.ceil(retry_ms / 1000)}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return {1, count + 1, 0}
"""


def _is_exempt_path(path: str) -> bool:
    if path in _EXEMPT_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _EXEMPT_PREFIXES)


def _extract_actor_key(request: Request) -> str:
    """Identify caller by verified JWT subject when present, otherwise client IP."""
    auth_header = request.headers.get("Authorization")
    if auth_header:
        parts = auth_header.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            try:
                user = decode_access_token(parts[1].strip())
                return str(user.id)
            except Exception:
                # Let endpoint auth return the proper 401; rate-limit by IP meanwhile.
                pass

    token_param = request.query_params.get("token")
    if token_param:
        try:
            user = decode_access_token(token_param)
            return str(user.id)
        except Exception:
            pass

    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-actor sliding-window rate limiter backed by Redis ZSETs."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        if not settings.RATE_LIMIT_ENABLED or request.method == "OPTIONS":
            return await call_next(request)

        path = request.url.path
        if _is_exempt_path(path):
            return await call_next(request)

        if request.method == "POST" and _LOCATION_PATH_RE.match(path):
            scope = "location"
            limit = settings.RATE_LIMIT_LOCATION_PER_MIN
        else:
            scope = "default"
            limit = settings.RATE_LIMIT_DEFAULT_PER_MIN

        actor_id = _extract_actor_key(request)
        key = rate_limit_key(scope, actor_id)
        now_ms = int(time.time() * 1000)
        member = f"{now_ms}:{uuid4().hex[:8]}"

        try:
            redis_client = get_redis_client()
            allowed, count, retry_after = await redis_client.eval(
                _SLIDING_WINDOW_LUA,
                1,
                key,
                str(now_ms),
                str(_WINDOW_MS),
                str(limit),
                member,
            )
        except Exception:
            # Fail open on transient Redis unavailability so rate-limiter outages don't halt traffic.
            logger.exception("Rate limiter Redis check failed; failing open for %s %s", request.method, path)
            return await call_next(request)

        remaining = max(0, limit - int(count))
        if int(allowed) == 0:
            retry_s = max(1, int(math.ceil(float(retry_after))))
            return error_response(
                status_code=429,
                code="RATE_LIMITED",
                message=f"Rate limit exceeded ({limit} requests per minute for scope '{scope}')",
                details={
                    "scope": scope,
                    "limit_per_min": limit,
                    "retry_after_seconds": retry_s,
                },
                headers={
                    "Retry-After": str(retry_s),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
