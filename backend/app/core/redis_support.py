"""Shared synchronous Redis client for cache, rate limits, and auth snapshots.

Every consumer that needs a process-wide Redis connection goes through
:func:`get_sync_redis`. The client is created lazily from ``settings.REDIS_URL``
and reused. ``None`` means Redis is not configured or the last connect failed —
callers must treat that as "use the in-process fallback", never as a reason to
skip a security check.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_client = None
_client_failed = False


def get_sync_redis():
    """Return a decode-responses Redis client, or ``None`` when Redis is unavailable."""
    global _client, _client_failed
    if not settings.REDIS_URL:
        return None
    if _client is not None:
        return _client
    if _client_failed:
        return None
    with _lock:
        if _client is not None:
            return _client
        if _client_failed:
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
            return _client
        except Exception as exc:
            _client_failed = True
            logger.warning("Shared Redis client unavailable (%s); callers will use the in-process fallback", exc)
            return None


def reset_sync_redis_for_tests() -> None:
    """Drop the cached client so a test can swap ``REDIS_URL`` or recover from a failure."""
    global _client, _client_failed
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
        _client = None
        _client_failed = False


def redis_get(key: str) -> Optional[str]:
    client = get_sync_redis()
    if client is None:
        return None
    try:
        return client.get(key)
    except Exception as exc:
        logger.warning("Redis GET failed for %s: %s", key, exc)
        return None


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
