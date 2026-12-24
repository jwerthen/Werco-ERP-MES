"""Shared Redis client reconnects after a failed first connect."""

import threading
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


def test_second_caller_gets_fallback_while_reconnect_in_flight(monkeypatch):
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:1/0")
    started = threading.Event()
    release = threading.Event()

    class SlowDownClient:
        def ping(self):
            started.set()
            release.wait(timeout=2)
            raise RuntimeError("redis still down")

        def close(self):
            pass

    monkeypatch.setattr(redis, "from_url", lambda *_args, **_kwargs: SlowDownClient())

    first_result = {}

    def _reconnect():
        first_result["client"] = get_sync_redis()

    worker = threading.Thread(target=_reconnect)
    worker.start()
    assert started.wait(timeout=1)

    began = time.monotonic()
    second = get_sync_redis()
    elapsed = time.monotonic() - began
    assert second is None
    assert elapsed < 0.2

    release.set()
    worker.join(timeout=2)
    assert first_result.get("client") is None
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", None)


def test_delete_waits_for_reconnect_and_removes_the_key(monkeypatch):
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:1/0")
    started = threading.Event()
    release = threading.Event()
    store = {"auth:user:1": "stale-snapshot"}

    class LiveClient:
        def ping(self):
            started.set()
            release.wait(timeout=2)
            return True

        def delete(self, *keys):
            for key in keys:
                store.pop(key, None)

        def close(self):
            pass

    monkeypatch.setattr(redis, "from_url", lambda *_args, **_kwargs: LiveClient())

    first_result = {}

    def _reconnect():
        first_result["client"] = get_sync_redis()

    worker = threading.Thread(target=_reconnect)
    worker.start()
    assert started.wait(timeout=1)

    deleted = {}

    def _delete():
        deleted["ok"] = redis_support.redis_delete("auth:user:1")

    deleter = threading.Thread(target=_delete)
    deleter.start()
    time.sleep(0.05)
    assert deleter.is_alive()
    assert "auth:user:1" in store

    release.set()
    worker.join(timeout=2)
    deleter.join(timeout=2)
    assert first_result.get("client") is not None
    assert deleted.get("ok") is True
    assert "auth:user:1" not in store
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", None)
