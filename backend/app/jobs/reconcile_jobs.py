"""Worker pass that reconciles open work orders off the dashboard request path.

Fans out one isolated pass per active company. Calls
``reconcile_open_work_orders``, which calls the one reconcile implementation.
Creates no purchase order and no work order.
"""

from __future__ import annotations

import logging

from app.db.session import SessionLocal, reset_session_after_failure
from app.jobs.notification_jobs import _active_company_ids
from app.services.open_work_order_reconcile_service import reconcile_open_work_orders

logger = logging.getLogger(__name__)


async def reconcile_open_work_orders_task() -> dict:
    """Reconcile open work orders for every active company."""
    totals = {"companies": 0, "changed": 0, "transitions": 0, "errors": 0}
    db = SessionLocal()
    try:
        for company_id in _active_company_ids(db):
            totals["companies"] += 1
            try:
                result = reconcile_open_work_orders(db, company_id)
                if result["committed"]:
                    totals["changed"] += 1
                    totals["transitions"] += result["transitions"]
            except Exception:
                logger.exception("Open work-order reconcile failed for company %s", company_id)
                totals["errors"] += 1
                reset_session_after_failure(db, f"company {company_id}")
        return totals
    finally:
        db.close()
