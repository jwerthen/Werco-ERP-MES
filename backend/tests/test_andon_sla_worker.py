"""Andon SLA worker: tenant isolation, OPEN-only escalation, no Labor AI email path."""

import inspect
from datetime import datetime, timedelta

from app.jobs import andon_jobs
from app.models.company import Company
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import WorkOrderBlocker, WorkOrderBlockerStatus
from app.services.andon_service import AndonService
from app.worker import ALL_CRON_JOBS


def _job(db, company_id, suffix):
    part = Part(
        company_id=company_id,
        part_number=f"ANDON-W-{suffix}",
        name="Worker part",
        part_type="manufactured",
        unit_of_measure="EA",
    )
    cell = WorkCenter(company_id=company_id, code=f"AW-{suffix}", name="Cell", work_center_type="mill")
    db.add_all([part, cell])
    db.flush()
    wo = WorkOrder(
        company_id=company_id,
        work_order_number=f"WO-ANDON-W-{suffix}",
        part_id=part.id,
        quantity_ordered=1,
        status=WorkOrderStatus.IN_PROGRESS,
    )
    db.add(wo)
    db.flush()
    op = WorkOrderOperation(
        company_id=company_id,
        work_order_id=wo.id,
        work_center_id=cell.id,
        sequence=10,
        name="Op",
        status=OperationStatus.ON_HOLD,
    )
    db.add(op)
    db.flush()
    return wo, op


def test_worker_registers_andon_cron():
    names = {job.name.removeprefix("cron:") for job in ALL_CRON_JOBS}
    assert "escalate_andon_sla_job" in names
    source = inspect.getsource(andon_jobs)
    assert "labor_ai" not in source
    assert "send_email" not in source
    assert "safe_broadcast" not in source


def test_escalate_is_tenant_scoped(db_session, test_company):
    other = Company(name="Other Andon", slug="andon-other", is_active=True)
    db_session.add(other)
    db_session.flush()
    wo_a, op_a = _job(db_session, test_company.id, "A")
    wo_b, op_b = _job(db_session, other.id, "B")
    old = datetime.utcnow() - timedelta(minutes=40)
    mine = WorkOrderBlocker(
        company_id=test_company.id,
        work_order_id=wo_a.id,
        operation_id=op_a.id,
        category="machine_down",
        severity="high",
        status=WorkOrderBlockerStatus.OPEN.value,
        title="Mine",
        reported_at=old,
        sla_minutes=2,
        raised_via="kiosk",
    )
    theirs = WorkOrderBlocker(
        company_id=other.id,
        work_order_id=wo_b.id,
        operation_id=op_b.id,
        category="machine_down",
        severity="high",
        status=WorkOrderBlockerStatus.OPEN.value,
        title="Theirs",
        reported_at=old,
        sla_minutes=2,
        raised_via="kiosk",
    )
    db_session.add_all([mine, theirs])
    db_session.commit()
    AndonService(db_session).escalate_company(company_id=test_company.id)
    db_session.commit()
    db_session.refresh(mine)
    db_session.refresh(theirs)
    assert mine.escalation_tier >= 1
    assert theirs.escalation_tier == 0
