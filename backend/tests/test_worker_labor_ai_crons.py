"""Labor AI's three crons (spec 5.5): registered, scheduled, selectable, results kept, per-company isolated.

Invented names only (the repo is public).
"""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.jobs import labor_ai_jobs
from app.jobs.notification_jobs import _active_company_ids
from app.services import (
    labor_ai_alerts,
    labor_ai_settings_service,
    labor_ai_state_service,
    labor_ai_sweep_service,
    labor_estimate_fill_service,
    labor_standards_service,
    production_calendar_service,
)
from app.services.production_calendar import current_production_day
from tests.services.labor_ai_helpers import ensure_company

pytestmark = [pytest.mark.unit]

NAMES = ("labor_ai_sweep_job", "learn_labor_standards_job", "labor_ai_daily_summary_job")


class _UnclosableSession:
    """The test session as the task's ``SessionLocal()``; its ``finally: db.close()`` must not detach it."""

    def __init__(self, db):
        self._db = db

    def close(self) -> None:
        pass

    def __getattr__(self, name):
        return getattr(self._db, name)


def _cron(name):
    from app.worker import ALL_CRON_JOBS

    matches = [job for job in ALL_CRON_JOBS if job.name == f"cron:{name}"]
    assert len(matches) == 1, name
    return matches[0]


# --------------------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------------------
def test_registered_in_crons_and_functions():
    import app.worker as worker

    function_names = {getattr(f, "__name__", "") for f in worker.WorkerSettings.functions}
    for name in NAMES:
        assert name in function_names
        assert _cron(name).coroutine is getattr(worker, name)


def test_schedules():
    sweep = _cron("labor_ai_sweep_job")
    assert sweep.minute == {2, 17, 32, 47} and sweep.hour is None
    learn = _cron("learn_labor_standards_job")
    assert (learn.hour, learn.minute) == (1, 45)
    summary = _cron("labor_ai_daily_summary_job")
    assert (summary.hour, summary.minute) == (6, 20)


def test_results_are_kept():
    for name in NAMES:
        job = _cron(name)
        assert job.keep_result_forever or (job.keep_result_s or 0) > 0, name


def test_allowlist_selection():
    from app.worker import ALL_CRON_JOBS, select_cron_jobs

    assert {job.name for job in select_cron_jobs("labor_ai_sweep_job")} == {"cron:labor_ai_sweep_job"}
    picked = select_cron_jobs("cron:learn_labor_standards_job,labor_ai_daily_summary_job")
    assert {job.name for job in picked} == {"cron:learn_labor_standards_job", "cron:labor_ai_daily_summary_job"}
    denied = select_cron_jobs("-labor_ai_sweep_job")
    assert "cron:labor_ai_sweep_job" not in {job.name for job in denied}
    assert len(denied) == len(ALL_CRON_JOBS) - 1
    assert {f"cron:{name}" for name in NAMES} <= {job.name for job in select_cron_jobs("all")}


def test_wrappers_delegate(monkeypatch):
    import app.worker as worker

    for name, task in (
        ("labor_ai_sweep_job", "labor_ai_sweep_task"),
        ("learn_labor_standards_job", "learn_labor_standards_task"),
        ("labor_ai_daily_summary_job", "labor_ai_daily_summary_task"),
    ):
        spy = AsyncMock(return_value={"task": task})
        monkeypatch.setattr(labor_ai_jobs, task, spy)
        assert asyncio.run(getattr(worker, name)({"job_id": "x"})) == {"task": task}
        spy.assert_awaited_once_with()


# --------------------------------------------------------------------------------------
# Per-company fan-out with isolated failures
# --------------------------------------------------------------------------------------
@pytest.fixture
def three_companies(db_session, monkeypatch):
    for cid in (1, 2, 3):
        ensure_company(db_session, cid)
    db_session.commit()
    monkeypatch.setattr(labor_ai_jobs, "SessionLocal", lambda: _UnclosableSession(db_session))
    return sorted(_active_company_ids(db_session))


def _flags(per_company=None):
    per_company = per_company or {}

    def fake(db, cid):
        values = {"enabled": True, "supervisor_alerts": True, "auto_close": True, **per_company.get(cid, {})}
        return SimpleNamespace(**values)

    return fake


def test_sweep_task_fans_out_and_isolates_a_failure(monkeypatch, three_companies):
    item = object()
    swept = []

    def fake_run_sweep(db, cid, *, now, trigger):
        assert trigger == "sweep"
        swept.append(cid)
        if cid == 3:
            raise RuntimeError("an invented failure")
        return SimpleNamespace(
            busy=False, disabled=False, closed=2, approved=1, alert_candidates=[item], paused=True, paused_count=7
        )

    digest = AsyncMock(return_value=1)
    paused = AsyncMock(return_value=True)
    monkeypatch.setattr(labor_ai_settings_service, "get_settings", _flags({2: {"enabled": False}}))
    monkeypatch.setattr(labor_ai_sweep_service, "run_sweep", fake_run_sweep)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_open_clock_digest", digest)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_paused", paused)

    totals = asyncio.run(labor_ai_jobs.labor_ai_sweep_task())

    others = [cid for cid in three_companies if cid not in (2, 3)]
    assert 2 not in swept and 3 in swept
    assert totals["companies"] == len(three_companies)
    assert totals["errors"] == 1
    assert totals["swept"] == len(others)
    assert totals["closed"] == 2 * len(others) and totals["approved"] == len(others)
    assert totals["digests"] == len(others) and totals["paused_alerts"] == len(others)
    assert {call.args[1] for call in digest.await_args_list} == set(others)
    assert all(call.args[2] == [item] for call in digest.await_args_list)
    assert {call.args[2] for call in paused.await_args_list} == {7}


def test_sweep_task_respects_alerts_off_and_a_busy_lease(monkeypatch, three_companies):
    def fake_run_sweep(db, cid, *, now, trigger):
        if cid == 2:
            return SimpleNamespace(busy=True)
        return SimpleNamespace(
            busy=False, disabled=False, closed=0, approved=0, alert_candidates=[object()], paused=False, paused_count=0
        )

    digest = AsyncMock(return_value=1)
    paused = AsyncMock(return_value=True)
    flags = {cid: {"supervisor_alerts": False} for cid in three_companies}
    monkeypatch.setattr(labor_ai_settings_service, "get_settings", _flags(flags))
    monkeypatch.setattr(labor_ai_sweep_service, "run_sweep", fake_run_sweep)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_open_clock_digest", digest)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_paused", paused)

    totals = asyncio.run(labor_ai_jobs.labor_ai_sweep_task())

    assert totals["busy"] == 1 and totals["errors"] == 0
    assert totals["swept"] == len(three_companies) - 1
    digest.assert_not_awaited()
    paused.assert_not_awaited()


def test_sweep_task_calls_the_digest_with_no_candidates_so_it_can_prune(monkeypatch, three_companies):
    """With alerts on, an empty sweep still reaches the digest (it prunes the announced set)."""

    def fake_run_sweep(db, cid, *, now, trigger):
        return SimpleNamespace(
            busy=False, disabled=False, closed=0, approved=0, alert_candidates=[], paused=False, paused_count=0
        )

    digest = AsyncMock(return_value=0)
    monkeypatch.setattr(labor_ai_settings_service, "get_settings", _flags({}))
    monkeypatch.setattr(labor_ai_sweep_service, "run_sweep", fake_run_sweep)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_open_clock_digest", digest)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_paused", AsyncMock(return_value=False))

    totals = asyncio.run(labor_ai_jobs.labor_ai_sweep_task())

    assert totals["digests"] == 0 and totals["errors"] == 0
    assert {call.args[1] for call in digest.await_args_list} == set(three_companies)
    assert all(call.args[2] == [] for call in digest.await_args_list)


def test_learn_task_runs_under_the_lease_and_releases_it(monkeypatch, three_companies):
    released = []

    def fake_acquire(db, cid, holder, *, now):
        assert holder == "learn"
        return None if cid == 2 else f"token-{cid}"

    def fake_learn(db, cid, *, now, trigger, lease_token):
        assert trigger == "nightly" and lease_token == f"token-{cid}"
        if cid == 3:
            raise RuntimeError("an invented failure")
        return SimpleNamespace(keys=5)

    monkeypatch.setattr(labor_ai_state_service, "acquire_lease", fake_acquire)
    monkeypatch.setattr(labor_ai_state_service, "release_lease", lambda db, cid, token: released.append((cid, token)))
    renewed = []
    monkeypatch.setattr(
        labor_ai_state_service, "renew_lease", lambda db, cid, token: renewed.append((cid, token)) or True
    )
    monkeypatch.setattr(labor_standards_service, "learn_company", fake_learn)
    monkeypatch.setattr(labor_estimate_fill_service, "nightly_pass", lambda db, cid, *, now: SimpleNamespace(
        filled=4, refreshed=1))  # fmt: skip

    totals = asyncio.run(labor_ai_jobs.learn_labor_standards_task())

    others = [cid for cid in three_companies if cid not in (2, 3)]
    assert totals["busy"] == 1 and totals["errors"] == 1
    assert totals["learned"] == len(others) and totals["keys"] == 5 * len(others)
    assert totals["filled"] == 4 * len(others) and totals["refreshed"] == len(others)
    # Every lease taken is released, the failed company's included; the busy one took none.
    assert sorted(released) == sorted((cid, f"token-{cid}") for cid in three_companies if cid != 2)
    # The lease is renewed between the learn and the estimate pass.
    assert sorted(renewed) == sorted((cid, f"token-{cid}") for cid in others)


def test_learn_task_stops_when_the_lease_was_lost(monkeypatch, three_companies):
    filled = []
    monkeypatch.setattr(labor_ai_state_service, "acquire_lease", lambda db, cid, holder, *, now: f"token-{cid}")
    monkeypatch.setattr(labor_ai_state_service, "release_lease", lambda db, cid, token: None)
    monkeypatch.setattr(labor_ai_state_service, "renew_lease", lambda db, cid, token: False)
    monkeypatch.setattr(
        labor_standards_service,
        "learn_company",
        lambda db, cid, *, now, trigger, lease_token: SimpleNamespace(keys=1),
    )
    monkeypatch.setattr(labor_estimate_fill_service, "nightly_pass", lambda db, cid, *, now: filled.append(cid))

    totals = asyncio.run(labor_ai_jobs.learn_labor_standards_task())

    assert filled == [] and totals["busy"] == len(three_companies)


def test_daily_summary_task_sends_the_previous_production_day(monkeypatch, three_companies):
    from app.services.production_calendar import unconfigured_calendar

    calendar = unconfigured_calendar()

    async def fake_summary(db, cid, day, *, now):
        if cid == 3:
            raise RuntimeError("an invented failure")
        assert day == current_production_day(calendar, now) - timedelta(days=1)
        return cid != 1

    summary = AsyncMock(side_effect=fake_summary)
    monkeypatch.setattr(labor_ai_settings_service, "get_settings", _flags({2: {"supervisor_alerts": False}}))
    monkeypatch.setattr(production_calendar_service, "load_production_calendar", lambda db, cid: calendar)
    monkeypatch.setattr(labor_ai_alerts, "dispatch_daily_summary", summary)

    totals = asyncio.run(labor_ai_jobs.labor_ai_daily_summary_task())

    called = {call.args[1] for call in summary.await_args_list}
    assert 2 not in called and {1, 3} <= called
    assert totals["errors"] == 1
    assert totals["skipped"] == 1  # company 1 had nothing to say
    assert totals["summaries"] == len([cid for cid in three_companies if cid not in (1, 2, 3)])


def test_real_services_on_an_empty_shop(three_companies):
    """No mocks below the session: each task completes on companies with no labor at all."""
    sweep = asyncio.run(labor_ai_jobs.labor_ai_sweep_task())
    learn = asyncio.run(labor_ai_jobs.learn_labor_standards_task())
    summary = asyncio.run(labor_ai_jobs.labor_ai_daily_summary_task())
    for totals in (sweep, learn, summary):
        assert totals["companies"] == len(three_companies)
        assert totals["errors"] == 0, totals
    assert sweep["digests"] == 0 and sweep["paused_alerts"] == 0
    assert summary["summaries"] == 0
