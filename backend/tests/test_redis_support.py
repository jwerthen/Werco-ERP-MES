"""Shared Redis client reconnects after a failed first connect."""

import time

import redis

from app.core import redis_support
from app.core.config import settings
from app.core.redis_support import get_sync_redis, reset_sync_redis_for_tests


def test_failed_first_connect_retries_after_cooldown(monkeypatch):
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:1/0")
    attempts = {"n": 0}

    class BoomClient:
        def ping(self):
            raise RuntimeError("redis down")

        def close(self):
            pass

    class OkClient:
        def ping(self):
            return True

        def close(self):
            pass

    def fake_from_url(*_args, **_kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return BoomClient()
        return OkClient()

    monkeypatch.setattr(redis, "from_url", fake_from_url)

    assert get_sync_redis() is None
    assert attempts["n"] == 1
    assert get_sync_redis() is None
    assert attempts["n"] == 1

    redis_support._failed_at = time.monotonic() - (redis_support._RETRY_COOLDOWN_SECONDS + 0.1)
    client = get_sync_redis()
    assert client is not None
    assert attempts["n"] == 2
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", None)
