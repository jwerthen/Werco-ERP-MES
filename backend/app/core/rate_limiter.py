"""Shared sliding-window rate limiter backed by Redis, with an in-process fallback.

Used by Hank (``POST /copilot/chat``) and outbound webhook delivery. Redis is the
cross-worker budget; when ``REDIS_URL`` is unset or Redis errors, the limiter
falls back to a process-local window so local dev and the SQLite test suite keep
enforcing the same limits. A total storage failure fail-opens (allows the call)
and logs ``rate_limiter_fail_open`` so a sustained outage is greppable.

A limit of 0 refuses every call (the Hank "disabled" setting).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Deque, Dict, Optional, Tuple

from app.core.redis_support import get_sync_redis

logger = logging.getLogger(__name__)

_LUA_SLIDING_WINDOW = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
  return 0
end
redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, math.ceil(window) + 1)
return 1
"""


class SlidingWindowRateLimiter:
    """One named budget. Keys are opaque strings chosen by the caller."""

    def __init__(self) -> None:
        self._memory: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._script = None

    def reset(self) -> None:
        """Clear the in-process fallback. Tests call this between cases."""
        with self._lock:
            self._memory.clear()
        self._script = None

    def allow(self, key: str, *, limit: int, window_seconds: float) -> bool:
        """Spend one unit of ``key``'s budget. False means the caller is over the limit."""
        if limit <= 0:
            return False
        redis_result = self._allow_redis(key, limit=limit, window_seconds=window_seconds)
        if redis_result is not None:
            return redis_result
        return self._allow_memory(key, limit=limit, window_seconds=window_seconds)

    def _allow_redis(self, key: str, *, limit: int, window_seconds: float) -> Optional[bool]:
        client = get_sync_redis()
        if client is None:
            return None
        try:
            if self._script is None:
                self._script = client.register_script(_LUA_SLIDING_WINDOW)
            now = time.time()
            allowed = self._script(
                keys=[f"ratelimit:{key}"],
                args=[now, window_seconds, limit, f"{now}:{uuid.uuid4().hex}"],
            )
            return bool(int(allowed))
        except Exception as exc:
            logger.warning(
                "rate_limiter_fail_open: Redis check failed for %s (%s); using in-process fallback", key, exc
            )
            return None

    def _allow_memory(self, key: str, *, limit: int, window_seconds: float) -> bool:
        now = time.monotonic()
        with self._lock:
            self._prune_memory(now, window_seconds)
            bucket = self._memory[key]
            while bucket and now - bucket[0] > window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                if not bucket:
                    del self._memory[key]
                return False
            bucket.append(now)
            return True

    def _prune_memory(self, now: float, window_seconds: float) -> None:
        stale = [key for key, seen in self._memory.items() if not seen or now - seen[-1] > window_seconds]
        for key in stale:
            del self._memory[key]


# Process-wide limiter shared by Hank and webhook delivery.
rate_limiter = SlidingWindowRateLimiter()


def check_rate_limit(key: str, *, limit: int, window_seconds: float = 60.0) -> bool:
    return rate_limiter.allow(key, limit=limit, window_seconds=window_seconds)


def reset_rate_limiter_for_tests() -> None:
    rate_limiter.reset()


def memory_bucket_snapshot() -> Dict[str, Tuple[float, ...]]:
    """Test helper: copy of the in-process fallback buckets."""
    with rate_limiter._lock:
        return {key: tuple(bucket) for key, bucket in rate_limiter._memory.items()}
