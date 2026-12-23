"""Shared synchronous Redis client for cache, rate limits, and auth snapshots.

Every consumer that needs a process-wide Redis connection goes through
:func:`get_sync_redis`. The client is created lazily from ``settings.REDIS_URL``
and reused. ``None`` means Redis is not configured or the last connect failed —
callers must treat that as "use the in-process fallback", never as a reason to
skip a security check.

A failed connect is retried after a short cooldown. A first failure must not
disable Redis for the life of the process.

Reconnect and ping run without holding callers that should fail open. A
second caller that arrives while a reconnect is in flight gets ``None``
immediately and uses the in-process fallback, so a stalled Redis cannot
stall authenticated requests.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional, Tuple

from app.core.config import settings

logger = logging.getLogger(__name__)

_RETRY_COOLDOWN_SECONDS = 1.0

_lock = threading.Lock()
_client = None
_failed_at = 0.0


def get_sync_redis():
    """Return a decode-responses Redis client, or ``None`` when Redis is unavailable."""
    global _client, _failed_at
    if not settings.REDIS_URL:
        return None
    if _client is not None:
        return _client
    now = time.monotonic()
    if _failed_at and (now - _failed_at) < _RETRY_COOLDOWN_SECONDS:
        return None
    # Do not wait on a reconnect. Auth and cache callers fail open to the
    # in-process fallback while another thread is connecting or pinging.
    if not _lock.acquire(blocking=False):
        return None
    try:
        if _client is not None:
            return _client
        now = time.monotonic()
        if _failed_at and (now - _failed_at) < _RETRY_COOLDOWN_SECONDS:
            return None
        try:
            import redis

            client = redis.from_url(
                settings.REDIS_URL,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
            client.ping()
            _client = client
            _failed_at = 0.0
            return _client
        except Exception as exc:
            _failed_at = time.monotonic()
            logger.warning("Shared Redis client unavailable (%s); callers will use the in-process fallback", exc)
            return None
    finally:
        _lock.release()


def reset_sync_redis_for_tests() -> None:
    """Drop the cached client so a test can swap ``REDIS_URL`` or recover from a failure."""
    global _client, _failed_at
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
        _client = None
        _failed_at = 0.0


def redis_is_healthy() -> bool:
    """True when a live Redis client is available for this process."""
    return get_sync_redis() is not None


def redis_read(key: str) -> Tuple[bool, Optional[str]]:
    """Read ``key``.

    Returns ``(True, value_or_none)`` when Redis answered, including a miss
    (``value`` is ``None``). Returns ``(False, None)`` when Redis is unavailable
    so the caller may use the in-process fallback. A miss while Redis is healthy
    must not fall through to process memory.
    """
    client = get_sync_redis()
    if client is None:
        return False, None
    try:
        return True, client.get(key)
    except Exception as exc:
        logger.warning("Redis GET failed for %s: %s", key, exc)
        return False, None


def redis_get(key: str) -> Optional[str]:
    _healthy, value = redis_read(key)
    return value


def redis_setex(key: str, ttl_seconds: int, value: str) -> bool:
    client = get_sync_redis()
    if client is None:
        return False
    try:
        client.setex(key, ttl_seconds, value)
        return True
    except Exception as exc:
        logger.warning("Redis SETEX failed for %s: %s", key, exc)
        return False


def redis_delete(*keys: str) -> None:
    if not keys:
        return
    client = get_sync_redis()
    if client is None:
        return
    try:
        client.delete(*keys)
    except Exception as exc:
        logger.warning("Redis DELETE failed for %s: %s", keys, exc)
