"""A webhook throttle retries later and does not count as a failed delivery."""

import asyncio
from unittest.mock import AsyncMock

from app.jobs import webhook_jobs
from app.models.webhook import WebhookDelivery
from app.services.webhook_service import WebhookService


class _SessionProxy:
    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


def test_throttled_webhook_retries_without_incrementing_failures(db_session, monkeypatch):
    hook = WebhookService(db_session).create_webhook(
        name="throttle-hook",
        url="https://example.test/hook",
        events=["work_order.completed"],
        secret="s3cret",
        company_id=1,
    )
    hook.failed_deliveries = 9
    db_session.commit()

    monkeypatch.setattr(webhook_jobs, "SessionLocal", lambda: _SessionProxy(db_session))
    monkeypatch.setattr(webhook_jobs, "_check_rate_limit", AsyncMock(return_value=False))
    enqueued = {}

    async def fake_enqueue(job_function, *args, **kwargs):
        enqueued["job"] = job_function
        enqueued["kwargs"] = kwargs
        return object()

    monkeypatch.setattr("app.core.queue.enqueue_job", fake_enqueue)

    result = asyncio.run(
        webhook_jobs.send_webhook_task(
            hook.id,
            "work_order.completed",
            {"work_order_id": 1},
            company_id=1,
        )
    )

    db_session.refresh(hook)
    assert result == {"delivered": False, "throttled": True, "retry": True}
    assert hook.failed_deliveries == 9
    assert hook.is_active is True
    assert db_session.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == hook.id).count() == 0
    assert enqueued["job"] == "send_webhook_job"
    assert enqueued["kwargs"]["_defer_by"] == webhook_jobs.RATE_LIMIT_WINDOW
    assert enqueued["kwargs"]["webhook_id"] == hook.id
