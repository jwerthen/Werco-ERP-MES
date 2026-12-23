"""Shared synchronous Redis client for cache, rate limits, and auth snapshots.

Every consumer that needs a process-wide Redis connection goes through
:func:`get_sync_redis`. The client is created lazily from ``settings.REDIS_URL``
and reused. ``None`` means Redis is not configured or the last connect failed —
callers must treat that as "use the in-process fallback", never as a reason to
skip a security check.

A failed connect is retried after a short cooldown. A first failure must not
disable Redis for the life of the process.

Reconnect and ping run without holding callers that should fail open. A
second reader that arrives while a reconnect is in flight gets ``None``
immediately and uses the in-process fallback, so a stalled Redis cannot
stall authenticated requests. Deletes wait for that reconnect: skipping an
authorization-cache invalidation would leave a stale snapshot in Redis.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional, Tuple

from app.core.config import settings

logger = logging.getLogger(__name__)

_RETRY_COOLDOWN_SECONDS = 1.0
_DELETE_WAIT_SECONDS = 2.0

_lock = threading.Lock()
_client = None
_failed_at = 0.0
_auth_invalidation_failed = False


def redis_configured() -> bool:
    return bool(settings.REDIS_URL)


def mark_auth_invalidation_failed() -> None:
    global _auth_invalidation_failed
    _auth_invalidation_failed = True


def auth_invalidation_incomplete() -> bool:
    """True when a prior auth-cache invalidation did not finish."""
    return _auth_invalidation_failed


def clear_auth_invalidation_failed() -> None:
    global _auth_invalidation_failed
    _auth_invalidation_failed = False


def consume_auth_invalidation_failed() -> bool:
    global _auth_invalidation_failed
    failed = _auth_invalidation_failed
    _auth_invalidation_failed = False
    return failed


def retry_failed_auth_invalidation(*, wait: bool = False) -> bool:
    """Bump ``auth:epoch`` after a failed invalidation if Redis is writable again.

    Cache reads must not trust snapshots while this returns False. The shared
    client may still be cached, so recovery cannot wait for a reconnect.
    ``wait=False`` is the read-path default: an in-flight reconnect must not
    stall an authenticated request.
    """
    if not _auth_invalidation_failed:
        return True
    client = get_sync_redis(wait=wait)
    if client is None:
        return False
    try:
        client.incr("auth:epoch")
    except Exception as exc:
        logger.warning("Auth cache epoch bump retry failed (%s)", exc)
        return False
    clear_auth_invalidation_failed()
    return True


def get_sync_redis(*, wait: bool = False):
    """Return a decode-responses Redis client, or ``None`` when Redis is unavailable.

    ``wait=False`` (reads, rate limits) returns immediately if another thread is
    connecting. ``wait=True`` (cache invalidation) waits for that connect so a
    delete is not skipped.
    """
    global _client, _failed_at
    if not settings.REDIS_URL:
        return None
    if _client is not None:
        return _client
    now = time.monotonic()
    if _failed_at and (now - _failed_at) < _RETRY_COOLDOWN_SECONDS:
        return None
    acquired = _lock.acquire(blocking=True, timeout=_DELETE_WAIT_SECONDS) if wait else _lock.acquire(blocking=False)
    if not acquired:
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
            if consume_auth_invalidation_failed():
                try:
                    client.incr("auth:epoch")
                except Exception as exc:
                    mark_auth_invalidation_failed()
                    logger.warning("Auth cache epoch bump failed after Redis reconnect (%s)", exc)
            return _client
        except Exception as exc:
            _failed_at = time.monotonic()
            logger.warning("Shared Redis client unavailable (%s); callers will use the in-process fallback", exc)
            return None
    finally:
        _lock.release()


def reset_sync_redis_for_tests() -> None:
    """Drop the cached client so a test can swap ``REDIS_URL`` or recover from a failure."""
    global _client, _failed_at, _auth_invalidation_failed
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
        _client = None
        _failed_at = 0.0
        _auth_invalidation_failed = False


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


def redis_setex(key: str, ttl_seconds: int, value: str, *, wait: bool = False) -> bool:
    client = get_sync_redis(wait=wait)
    if client is None:
        if wait and redis_configured():
            mark_auth_invalidation_failed()
        return False
    try:
        client.setex(key, ttl_seconds, value)
        return True
    except Exception as exc:
        logger.warning("Redis SETEX failed for %s: %s", key, exc)
        if wait and redis_configured():
            mark_auth_invalidation_failed()
        return False


def redis_set(key: str, value: str, *, wait: bool = True) -> bool:
    """Write ``key`` with no TTL. Used to poison a generation after a failed INCR."""
    client = get_sync_redis(wait=wait)
    if client is None:
        if redis_configured():
            mark_auth_invalidation_failed()
        return False
    try:
        client.set(key, value)
        return True
    except Exception as exc:
        logger.warning("Redis SET failed for %s: %s", key, exc)
        if redis_configured():
            mark_auth_invalidation_failed()
        return False


def redis_incr(key: str, *, wait: bool = True) -> Optional[int]:
    client = get_sync_redis(wait=wait)
    if client is None:
        if redis_configured():
            mark_auth_invalidation_failed()
        return None
    try:
        return int(client.incr(key))
    except Exception as exc:
        logger.warning("Redis INCR failed for %s: %s", key, exc)
        if redis_configured():
            mark_auth_invalidation_failed()
        return None


_FILL_IF_GEN_LUA = """
local gen = redis.call('GET', KEYS[1])
if gen == false then
  if ARGV[1] ~= '0' then return 0 end
  redis.call('SET', KEYS[1], '0')
elseif gen ~= ARGV[1] then
  return 0
end
redis.call('SETEX', KEYS[2], ARGV[2], ARGV[3])
return 1
"""


def redis_setex_if_gen(gen_key: str, cache_key: str, expected_gen: int, ttl_seconds: int, value: str) -> bool:
    """Store ``value`` only when ``gen_key`` still equals ``expected_gen``."""
    client = get_sync_redis()
    if client is None:
        return False
    try:
        if hasattr(client, "eval"):
            stored = client.eval(
                _FILL_IF_GEN_LUA, 2, gen_key, cache_key, str(int(expected_gen)), int(ttl_seconds), value
            )
            return int(stored or 0) == 1
        current = client.get(gen_key)
        if current is None:
            if int(expected_gen) != 0:
                return False
            if hasattr(client, "set"):
                client.set(gen_key, "0")
            else:
                client.setex(gen_key, max(int(ttl_seconds), 1), "0")
        elif str(current) != str(int(expected_gen)):
            return False
        client.setex(cache_key, ttl_seconds, value)
        return True
    except Exception as exc:
        logger.warning("Redis conditional SETEX failed for %s: %s", cache_key, exc)
        return False


def redis_delete(*keys: str, wait: bool = True) -> bool:
    if not keys:
        return True
    client = get_sync_redis(wait=wait)
    if client is None:
        if redis_configured():
            mark_auth_invalidation_failed()
        return False
    try:
        client.delete(*keys)
        return True
    except Exception as exc:
        logger.warning("Redis DELETE failed for %s: %s", keys, exc)
        if redis_configured():
            mark_auth_invalidation_failed()
        return False
