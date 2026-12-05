"""Labor AI's three crons (spec 5.5). Each fans out over the active companies, one isolated
pass per company (invariant 1), with a per-company try/except that resets the shared session
so one tenant's failure never leaks into the next (the ``check_late_work_orders_task`` pattern).

* :func:`labor_ai_sweep_task` (``minute={2,17,32,47}``) -- for each company with Labor AI
  enabled: ``run_sweep``, then the open-clock digest when ``supervisor_alerts`` is on, then the
  paused alert when the breaker paused automatic closes.
* :func:`learn_labor_standards_task` (``01:45``) -- under the company's ``learn`` lease:
  ``learn_company`` then the nightly estimate pass (``nightly_pass`` checks its own settings).
* :func:`labor_ai_daily_summary_task` (``06:20``) -- the previous production day's summary
  when ``enabled`` and ``supervisor_alerts``.

None of them creates a purchase order or a work order (``test_cron_never_creates_supply.py``).
Each returns flat counts for the worker's job-result telemetry.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from app.db.session import SessionLocal, reset_session_after_failure
from app.jobs.notification_jobs import _active_company_ids

logger = logging.getLogger(__name__)


async def labor_ai_sweep_task() -> dict:
    """One Labor AI sweep per enabled company, then its supervisor alerts."""
    from app.services import labor_ai_alerts
    from app.services.labor_ai_settings_service import get_settings
    from app.services.labor_ai_sweep_service import run_sweep
    from app.services.production_calendar import current_production_day
    from app.services.production_calendar_service import load_production_calendar

    totals = {
        "companies": 0,
        "swept": 0,
        "busy": 0,
        "closed": 0,
        "approved": 0,
        "digests": 0,
        "paused_alerts": 0,
        "errors": 0,
    }
    db = SessionLocal()
    try:
        for cid in _active_company_ids(db):
            totals["companies"] += 1
            try:
                if not get_settings(db, cid).enabled:
                    continue
                now = datetime.utcnow()
                result = run_sweep(db, cid, now=now, trigger="sweep")
                if result.busy:
                    totals["busy"] += 1
                    logger.info("Labor AI sweep for company %s skipped: lease held", cid)
                    continue
                if result.disabled:
                    continue
                totals["swept"] += 1
                totals["closed"] += result.closed
                totals["approved"] += result.approved
                # Re-read: the sweep commits, and an Admin may have changed the settings meanwhile.
                settings = get_settings(db, cid)
                calendar = load_production_calendar(db, cid)
                # Called with an empty list too: that prunes the announced set (a clock whose
                # still-working hold later expires is announced again).
                if settings.supervisor_alerts:
                    totals["digests"] += await labor_ai_alerts.dispatch_open_clock_digest(
                        db, cid, result.alert_candidates, calendar=calendar
                    )
                if result.paused:
                    day = current_production_day(calendar, now)
                    if await labor_ai_alerts.dispatch_paused(db, cid, result.paused_count, day):
                        totals["paused_alerts"] += 1
            except Exception as exc:
                totals["errors"] += 1
                logger.error("Labor AI sweep failed for company %s: %s", cid, exc)
                reset_session_after_failure(db, f"the Labor AI sweep for company {cid}")
        logger.info("Labor AI sweep: %s", totals)
        return totals
    finally:
        db.close()


async def learn_labor_standards_task() -> dict:
    """Rebuild each company's learned standards, then fill blank estimates, under the learn lease."""
    from app.services.labor_ai_state_service import acquire_lease, release_lease, renew_lease
    from app.services.labor_estimate_fill_service import nightly_pass
    from app.services.labor_standards_service import learn_company

    totals = {"companies": 0, "learned": 0, "busy": 0, "keys": 0, "filled": 0, "refreshed": 0, "errors": 0}
    db = SessionLocal()
    try:
        for cid in _active_company_ids(db):
            totals["companies"] += 1
            token = None
            try:
                now = datetime.utcnow()
                token = acquire_lease(db, cid, "learn", now=now)
                if token is None:
                    totals["busy"] += 1
                    logger.info("Labor AI learn for company %s skipped: lease held", cid)
                    continue
                learned = learn_company(db, cid, now=now, trigger="nightly", lease_token=token)
                totals["learned"] += 1
                totals["keys"] += learned.keys
                if not renew_lease(db, cid, token):
                    totals["busy"] += 1  # the learn outlived its lease; another holder runs now
                    continue
                filled = nightly_pass(db, cid, now=now)
                totals["filled"] += filled.filled
                totals["refreshed"] += filled.refreshed
            except Exception as exc:
                totals["errors"] += 1
                logger.error("Labor AI learn failed for company %s: %s", cid, exc)
                reset_session_after_failure(db, f"the Labor AI learner for company {cid}")
            finally:
                if token is not None:
                    try:
                        release_lease(db, cid, token)
                    except Exception as exc:  # the lease expires on its own (TTL)
                        logger.error("Labor AI lease release failed for company %s: %s", cid, exc)
                        reset_session_after_failure(db, f"the Labor AI lease release for company {cid}")
        logger.info("Labor AI learn: %s", totals)
        return totals
    finally:
        db.close()


async def labor_ai_daily_summary_task() -> dict:
    """The previous production day's Labor AI summary, per company with alerts on."""
    from app.services import labor_ai_alerts
    from app.services.labor_ai_settings_service import get_settings
    from app.services.production_calendar import current_production_day
    from app.services.production_calendar_service import load_production_calendar

    totals = {"companies": 0, "summaries": 0, "skipped": 0, "errors": 0}
    db = SessionLocal()
    try:
        for cid in _active_company_ids(db):
            totals["companies"] += 1
            try:
                settings = get_settings(db, cid)
                if not (settings.enabled and settings.supervisor_alerts):
                    continue
                now = datetime.utcnow()
                day = current_production_day(load_production_calendar(db, cid), now) - timedelta(days=1)
                if await labor_ai_alerts.dispatch_daily_summary(db, cid, day, now=now):
                    totals["summaries"] += 1
                else:
                    totals["skipped"] += 1
            except Exception as exc:
                totals["errors"] += 1
                logger.error("Labor AI daily summary failed for company %s: %s", cid, exc)
                reset_session_after_failure(db, f"the Labor AI daily summary for company {cid}")
        logger.info("Labor AI daily summary: %s", totals)
        return totals
    finally:
        db.close()
