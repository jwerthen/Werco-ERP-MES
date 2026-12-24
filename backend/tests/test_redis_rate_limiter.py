"""Shared Redis / in-process rate limiter used by Hank and webhook delivery."""

import asyncio

import pytest

from app.core.rate_limiter import check_rate_limit, rate_limiter, reset_rate_limiter_for_tests
from app.jobs import webhook_jobs


@pytest.fixture(autouse=True)
def _reset():
    reset_rate_limiter_for_tests()
    yield
    reset_rate_limiter_for_tests()


def test_in_process_fallback_enforces_the_limit():
    assert check_rate_limit("unit:a", limit=2, window_seconds=60)
    assert check_rate_limit("unit:a", limit=2, window_seconds=60)
    assert check_rate_limit("unit:a", limit=2, window_seconds=60) is False


def test_keys_do_not_share_a_budget():
    assert check_rate_limit("unit:a", limit=1, window_seconds=60)
    assert check_rate_limit("unit:b", limit=1, window_seconds=60)
    assert check_rate_limit("unit:a", limit=1, window_seconds=60) is False


def test_zero_limit_refuses_every_call():
    assert check_rate_limit("unit:off", limit=0, window_seconds=60) is False


def test_redis_path_uses_the_shared_client(monkeypatch):
    class FakeScript:
        def __init__(self):
            self.counts = {}

        def __call__(self, keys, args):
            key = keys[0]
            limit = int(args[2])
            self.counts[key] = self.counts.get(key, 0) + 1
            return 1 if self.counts[key] <= limit else 0

    class FakeRedis:
        def __init__(self):
            self.script = FakeScript()

        def register_script(self, _lua):
            return self.script

    fake = FakeRedis()
    monkeypatch.setattr("app.core.rate_limiter.get_sync_redis", lambda: fake)
    rate_limiter._script = None
    assert check_rate_limit("redis:a", limit=1, window_seconds=60)
    assert check_rate_limit("redis:a", limit=1, window_seconds=60) is False


def test_redis_error_falls_back_to_memory(monkeypatch):
    class BoomRedis:
        def register_script(self, _lua):
            raise RuntimeError("redis down")

    monkeypatch.setattr("app.core.rate_limiter.get_sync_redis", lambda: BoomRedis())
    rate_limiter._script = None
    assert check_rate_limit("fallback:a", limit=1, window_seconds=60)
    assert check_rate_limit("fallback:a", limit=1, window_seconds=60) is False


def test_webhook_rate_limit_uses_the_shared_limiter(monkeypatch):
    monkeypatch.setattr(webhook_jobs, "RATE_LIMIT", 1)
    assert asyncio.run(webhook_jobs._check_rate_limit(42)) is True
    assert asyncio.run(webhook_jobs._check_rate_limit(42)) is False
    assert asyncio.run(webhook_jobs._check_rate_limit(43)) is True
