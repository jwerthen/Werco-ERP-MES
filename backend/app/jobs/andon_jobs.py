"""Five-minute Andon SLA escalation cron.

Fans out one isolated pass per active company. Escalates OPEN (unacknowledged)
blockers whose SLA windows have elapsed. Does not send Labor AI email and does
not create purchase orders or work orders.
"""

from __future__ import annotations

import logging

from app.core.realtime import safe_broadcast
from app.core.websocket import broadcast_dashboard_update, broadcast_shop_floor_update
from app.db.session import SessionLocal, reset_session_after_failure
from app.jobs.notification_jobs import _active_company_ids
from app.services.andon_service import AndonService

logger = logging.getLogger(__name__)


async def escalate_andon_sla_task() -> dict:
    totals = {"companies": 0, "escalated": 0, "errors": 0}
    db = SessionLocal()
    try:
        for company_id in _active_company_ids(db):
            totals["companies"] += 1
            try:
                service = AndonService(db)
                count = service.escalate_company(company_id=company_id)
                db.commit()
                totals["escalated"] += count
                if count:
                    safe_broadcast(
                        broadcast_dashboard_update,
                        {"event": "andon_escalated", "count": count},
                        company_id=company_id,
                    )
                    safe_broadcast(
                        broadcast_shop_floor_update,
                        None,
                        {"event": "andon_escalated", "count": count},
                        company_id=company_id,
                    )
            except Exception:
                logger.exception("Andon SLA escalation failed for company %s", company_id)
                totals["errors"] += 1
                reset_session_after_failure(db)
        return totals
    finally:
        db.close()
