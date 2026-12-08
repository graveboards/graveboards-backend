"""Atomic fixed-window counters for per-identity request limits."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from app.exceptions import TooManyRequests
from app.observability.metrics.rate_limit import rate_limit_attempts_total

if TYPE_CHECKING:
    from app.redis_client import RedisClient

__all__ = ["enforce_window"]

# Increment the window counter and give it a TTL on first use. A lost expiry can
# only strand one bucket because the key includes the bucket number.
_WINDOW_SCRIPT = """
local current = redis.call("INCR", KEYS[1])
if current == 1 then
    redis.call("EXPIRE", KEYS[1], ARGV[1])
end
return {current, redis.call("TTL", KEYS[1])}
"""


async def enforce_window(
    rc: RedisClient,
    *,
    namespace: str,
    identity: str,
    max_requests: int,
    window: int,
    endpoint: str,
) -> None:
    """Count one request in the current window and raise when the limit is exceeded.

    The counter is keyed by the window bucket, so a failed expiry can only affect
    the current window instead of locking an identity out permanently.
    """
    bucket = int(time.time()) // window
    key = f"{namespace}:{identity}:{bucket}"
    current, ttl = await rc.eval(_WINDOW_SCRIPT, 1, key, window)

    if current > max_requests:
        rate_limit_attempts_total.labels(endpoint=endpoint, result="blocked").inc()
        retry_after = ttl if isinstance(ttl, int) and ttl > 0 else window
        raise TooManyRequests(
            detail="Too many requests. Please wait a moment and try again.",
            headers={"Retry-After": str(max(1, retry_after))},
        )

    rate_limit_attempts_total.labels(endpoint=endpoint, result="allowed").inc()
