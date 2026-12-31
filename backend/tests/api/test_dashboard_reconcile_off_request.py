"""Dashboard GET no longer reconciles; the worker job and remaining heal reads do.

The floor must still see the right READY / COMPLETE state:
* a dashboard poll leaves stored status alone;
* ``reconcile_open_work_orders`` applies the one reconcile implementation;
* a DRAFT work order is never promoted;
* another company's open work is untouched;
* turning ``sequential_operations`` off promotes on that write, so the kiosk
  does not wait for a later dashboard poll that no longer heals.
"""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.company import Company
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import (
    OperationStatus,
    WorkOrder,
    WorkOrderOperation,
    WorkOrderStatus,
    WorkOrderType,
)
from app.services.open_work_order_reconcile_service import reconcile_open_work_orders

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_A = 1
COMPANY_B = 903
TEST_PASSWORD_HASH = "$2b$12$abcdefghijklmnopqrstuv"
_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _ensure_company(db: Session, company_id: int) -> None:
    if db.query(Company).filter(Company.id == company_id).first():
        return
    db.add(Company(id=company_id, name=f"Co {company_id}", slug=f"co-{company_id}", is_active=True))
    db.commit()


def make_user(db: Session, *, company_id: int = COMPANY_A) -> User:
    _ensure_company(db, company_id)
    n = _next()
    user = User(
        email=f"dashrec-{n}@co{company_id}.test",
        employee_id=f"DR-{company_id}-{n:05d}",
        first_name="Dash",
        last_name="Rec",
        hashed_password=TEST_PASSWORD_HASH,
        role=UserRole.ADMIN,
        is_active=True,
        company_id=company_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def headers_for(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def make_stranded_pool(db: Session, *, company_id: int, wo_status: WorkOrderStatus) -> tuple:
    _ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=f"DR-P-{company_id}-{n}",
        name="pool part",
        part_type="manufactured",
        unit_of_measure="each",
        is_active=True,
        company_id=company_id,
    )
    wc = WorkCenter(
        name=f"DR-WC-{company_id}-{n}",
        code=f"DR-WC-{company_id}-{n}",
        work_center_type="press_brake",
        hourly_rate=100,
        capacity_hours_per_day=8.0,
        is_active=True,
        company_id=company_id,
    )
    db.add_all([part, wc])
    db.flush()
    wo = WorkOrder(
        work_order_number=f"DR-WO-{company_id}-{n:05d}",
        part_id=part.id,
        work_order_type=WorkOrderType.PRODUCTION.value,
        sequential_operations=False,
        quantity_ordered=2,
        status=wo_status,
        priority=3,
        due_date=date.today() + timedelta(days=7),
        company_id=company_id,
    )
    db.add(wo)
    db.flush()
    ops = []
    for sequence in (10, 20):
        op = WorkOrderOperation(
            work_order_id=wo.id,
            work_center_id=wc.id,
            sequence=sequence,
            operation_number=str(sequence),
            name=f"Step {sequence}",
            status=OperationStatus.PENDING,
            company_id=company_id,
        )
        db.add(op)
        ops.append(op)
    db.commit()
    return wo, ops


def test_dashboard_get_does_not_promote_a_stranded_pool(client: TestClient, db_session: Session):
    user = make_user(db_session)
    _wo, ops = make_stranded_pool(db_session, company_id=COMPANY_A, wo_status=WorkOrderStatus.RELEASED)

    response = client.get("/api/v1/shop-floor/dashboard", headers=headers_for(user))
    assert response.status_code == 200, response.text

    db_session.expire_all()
    assert [db_session.get(WorkOrderOperation, op.id).status for op in ops] == [
        OperationStatus.PENDING,
        OperationStatus.PENDING,
    ]


def test_reconcile_job_promotes_a_released_pool_and_leaves_a_draft_alone(db_session: Session):
    _released, released_ops = make_stranded_pool(db_session, company_id=COMPANY_A, wo_status=WorkOrderStatus.RELEASED)
    _draft, draft_ops = make_stranded_pool(db_session, company_id=COMPANY_A, wo_status=WorkOrderStatus.DRAFT)
    _other, other_ops = make_stranded_pool(db_session, company_id=COMPANY_B, wo_status=WorkOrderStatus.RELEASED)

    result = reconcile_open_work_orders(db_session, COMPANY_A)
    assert result["committed"] is True

    db_session.expire_all()
    assert [db_session.get(WorkOrderOperation, op.id).status for op in released_ops] == [
        OperationStatus.READY,
        OperationStatus.READY,
    ]
    assert [db_session.get(WorkOrderOperation, op.id).status for op in draft_ops] == [
        OperationStatus.PENDING,
        OperationStatus.PENDING,
    ]
    assert [db_session.get(WorkOrderOperation, op.id).status for op in other_ops] == [
        OperationStatus.PENDING,
        OperationStatus.PENDING,
    ]


def test_turning_sequencing_off_promotes_without_a_dashboard_read(client: TestClient, db_session: Session):
    user = make_user(db_session)
    wo, ops = make_stranded_pool(db_session, company_id=COMPANY_A, wo_status=WorkOrderStatus.RELEASED)
    wo.sequential_operations = True
    ops[0].status = OperationStatus.READY
    db_session.commit()

    response = client.put(
        f"/api/v1/work-orders/{wo.id}",
        headers=headers_for(user),
        json={"version": wo.version, "sequential_operations": False},
    )
    assert response.status_code == 200, response.text

    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, ops[1].id).status == OperationStatus.READY

    dashboard = client.get("/api/v1/shop-floor/dashboard", headers=headers_for(user))
    assert dashboard.status_code == 200, dashboard.text
    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, ops[1].id).status == OperationStatus.READY


def test_reconcile_job_is_registered_on_the_worker():
    from app.worker import ALL_CRON_JOBS, WorkerSettings, reconcile_open_work_orders_job

    assert reconcile_open_work_orders_job in WorkerSettings.functions
    matches = [job for job in ALL_CRON_JOBS if job.name == "cron:reconcile_open_work_orders_job"]
    assert len(matches) == 1
    assert matches[0].second == {0, 30}
