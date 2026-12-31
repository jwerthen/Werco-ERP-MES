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
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.inventory import InventoryItem, InventoryTransaction, TransactionType
from app.models.operational_event import OperationalEvent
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
from app.models.work_order_material import AllocationSource, AllocationStatus, WorkOrderMaterialAllocation
from app.services.open_work_order_reconcile_service import reconcile_open_work_orders
from tests.api.completion_test_helpers import make_closed_time_entry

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
    from app.worker import ALL_CRON_JOBS, WorkerSettings, reconcile_open_work_orders_job, select_cron_jobs

    assert reconcile_open_work_orders_job in WorkerSettings.functions
    matches = [job for job in ALL_CRON_JOBS if job.name == "cron:reconcile_open_work_orders_job"]
    assert len(matches) == 1
    assert matches[0].second == {0, 30}
    default_names = {job.name for job in select_cron_jobs("")}
    all_names = {job.name for job in select_cron_jobs("all")}
    assert "cron:reconcile_open_work_orders_job" in default_names
    assert default_names == all_names == {job.name for job in ALL_CRON_JOBS}
    allowlist = {job.name for job in select_cron_jobs("check_hank_watches_job")}
    assert "cron:reconcile_open_work_orders_job" not in allowlist


def _finished_job(db: Session, *, user: User, suffix: str, quantity: float = 4) -> tuple:
    n = _next()
    part = Part(
        part_number=f"DR-FG-{suffix}-{n}",
        name="finished part",
        part_type="manufactured",
        unit_of_measure="each",
        is_active=True,
        company_id=user.company_id,
    )
    wc = WorkCenter(
        name=f"DR-FG-WC-{suffix}-{n}",
        code=f"DR-FG-WC-{suffix}-{n}",
        work_center_type="press_brake",
        hourly_rate=100,
        capacity_hours_per_day=8.0,
        is_active=True,
        company_id=user.company_id,
    )
    db.add_all([part, wc])
    db.flush()
    wo = WorkOrder(
        work_order_number=f"DR-FG-{suffix}-{n:05d}",
        part_id=part.id,
        work_order_type=WorkOrderType.PRODUCTION.value,
        quantity_ordered=quantity,
        quantity_complete=0,
        status=WorkOrderStatus.IN_PROGRESS,
        priority=3,
        due_date=date.today() + timedelta(days=7),
        company_id=user.company_id,
    )
    db.add(wo)
    db.flush()
    op = WorkOrderOperation(
        work_order_id=wo.id,
        work_center_id=wc.id,
        sequence=10,
        operation_number="10",
        name="Finish",
        status=OperationStatus.IN_PROGRESS,
        company_id=user.company_id,
    )
    db.add(op)
    db.flush()
    return part, wo, op, wc


def _receipts(db: Session, work_order_id: int) -> list:
    return (
        db.query(InventoryTransaction)
        .filter(
            InventoryTransaction.reference_type == "work_order",
            InventoryTransaction.reference_id == work_order_id,
            InventoryTransaction.transaction_type == TransactionType.RECEIVE,
        )
        .all()
    )


def test_reconcile_job_attributes_each_receipt_to_that_work_orders_labor(db_session: Session):
    first = make_user(db_session)
    second = make_user(db_session)
    _part_a, wo_a, op_a, wc_a = _finished_job(db_session, user=first, suffix="A")
    _part_b, wo_b, op_b, wc_b = _finished_job(db_session, user=second, suffix="B")
    make_closed_time_entry(db_session, user=first, op=op_a, wo=wo_a, wc=wc_a, quantity_produced=4, commit=False)
    make_closed_time_entry(db_session, user=second, op=op_b, wo=wo_b, wc=wc_b, quantity_produced=4, commit=False)
    db_session.commit()

    result = reconcile_open_work_orders(db_session, COMPANY_A)
    assert result["committed"] is True

    db_session.expire_all()
    assert db_session.get(WorkOrder, wo_a.id).status == WorkOrderStatus.COMPLETE
    assert db_session.get(WorkOrder, wo_b.id).status == WorkOrderStatus.COMPLETE
    assert {row.created_by for row in _receipts(db_session, wo_a.id)} == {first.id}
    assert {row.created_by for row in _receipts(db_session, wo_b.id)} == {second.id}
    events = (
        db_session.query(OperationalEvent)
        .filter(
            OperationalEvent.work_order_id.in_([wo_a.id, wo_b.id]),
            OperationalEvent.event_type == "work_order_completed",
        )
        .all()
    )
    by_wo = {event.work_order_id: event.user_id for event in events}
    assert by_wo[wo_a.id] == first.id
    assert by_wo[wo_b.id] == second.id


def test_reconcile_job_does_not_commit_a_completion_without_labor_and_retries_the_receipt(db_session: Session):
    user = make_user(db_session)
    _part, wo, op, wc = _finished_job(db_session, user=user, suffix="RETRY")
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 4
    db_session.commit()

    before = db_session.get(WorkOrder, wo.id)
    header_before = (
        before.status,
        before.actual_start,
        before.actual_end,
        before.quantity_complete,
        before.current_operation_id,
    )
    reconcile_open_work_orders(db_session, COMPANY_A)
    db_session.expire_all()
    stored = db_session.get(WorkOrder, wo.id)
    assert stored.status != WorkOrderStatus.COMPLETE
    assert (
        stored.status,
        stored.actual_start,
        stored.actual_end,
        stored.quantity_complete,
        stored.current_operation_id,
    ) == header_before
    assert _receipts(db_session, wo.id) == []

    make_closed_time_entry(db_session, user=user, op=op, wo=wo, wc=wc, quantity_produced=4)
    second = reconcile_open_work_orders(db_session, COMPANY_A)
    assert second["committed"] is True
    db_session.expire_all()
    assert db_session.get(WorkOrder, wo.id).status == WorkOrderStatus.COMPLETE
    assert {row.created_by for row in _receipts(db_session, wo.id)} == {user.id}


def test_reconcile_job_does_not_rewrite_a_historical_terminal_work_order(db_session: Session):
    user = make_user(db_session)
    _part, wo, op, wc = _finished_job(db_session, user=user, suffix="HIST")
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 4
    wo.status = WorkOrderStatus.COMPLETE
    wo.quantity_complete = 4
    db_session.commit()
    make_closed_time_entry(db_session, user=user, op=op, wo=wo, wc=wc, quantity_produced=4)
    assert _receipts(db_session, wo.id) == []

    result = reconcile_open_work_orders(db_session, COMPANY_A)
    assert result["committed"] is False
    db_session.expire_all()
    assert db_session.get(WorkOrder, wo.id).status == WorkOrderStatus.COMPLETE
    assert _receipts(db_session, wo.id) == []


@pytest.mark.parametrize(
    "work_order_type",
    [WorkOrderType.LASER_CUTTING.value, WorkOrderType.BATCH_POOL.value],
)
def test_reconcile_job_completes_a_receipt_exempt_job_without_labor(db_session: Session, work_order_type: str):
    user = make_user(db_session)
    _part, wo, op, _wc = _finished_job(db_session, user=user, suffix=work_order_type[:4].upper())
    wo.work_order_type = work_order_type
    if work_order_type == WorkOrderType.LASER_CUTTING.value:
        wo.part_id = None
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 4
    db_session.commit()

    result = reconcile_open_work_orders(db_session, COMPANY_A)
    assert result["committed"] is True
    db_session.expire_all()
    assert db_session.get(WorkOrder, wo.id).status == WorkOrderStatus.COMPLETE
    assert _receipts(db_session, wo.id) == []


def test_reconcile_job_withholds_a_tied_laser_job_until_labor_can_consume_the_tie(db_session: Session):
    user = make_user(db_session)
    _part, wo, op, wc = _finished_job(db_session, user=user, suffix="TIE")
    wo.work_order_type = WorkOrderType.LASER_CUTTING.value
    wo.part_id = None
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 4
    sheet = Part(
        part_number=f"DR-SHEET-{_next()}",
        name="nest sheet",
        part_type="raw_material",
        unit_of_measure="each",
        is_active=True,
        company_id=user.company_id,
    )
    db_session.add(sheet)
    db_session.flush()
    db_session.add(
        InventoryItem(
            part_id=sheet.id,
            location="RAW-A",
            warehouse="MAIN",
            quantity_on_hand=10,
            quantity_allocated=0,
            quantity_available=10,
            lot_number="LOT-TIE",
            unit_cost=2.0,
            status="available",
            is_active=True,
            company_id=user.company_id,
        )
    )
    db_session.add(
        WorkOrderMaterialAllocation(
            company_id=user.company_id,
            work_order_id=wo.id,
            work_order_operation_id=op.id,
            part_id=sheet.id,
            source=AllocationSource.NEST,
            status=AllocationStatus.OPEN,
            qty_per_run=1.0,
            qty_planned=4.0,
            unit_of_measure="each",
            qty_consumed=0.0,
        )
    )
    db_session.commit()

    reconcile_open_work_orders(db_session, COMPANY_A)
    db_session.expire_all()
    assert db_session.get(WorkOrder, wo.id).status != WorkOrderStatus.COMPLETE
    issues = (
        db_session.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == COMPANY_A,
            InventoryTransaction.part_id == sheet.id,
            InventoryTransaction.transaction_type == TransactionType.ISSUE,
        )
        .all()
    )
    assert issues == []

    make_closed_time_entry(db_session, user=user, op=op, wo=wo, wc=wc, quantity_produced=4)
    second = reconcile_open_work_orders(db_session, COMPANY_A)
    assert second["committed"] is True
    db_session.expire_all()
    assert db_session.get(WorkOrder, wo.id).status == WorkOrderStatus.COMPLETE
    issues = (
        db_session.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == COMPANY_A,
            InventoryTransaction.part_id == sheet.id,
            InventoryTransaction.transaction_type == TransactionType.ISSUE,
        )
        .all()
    )
    assert issues
    assert {row.created_by for row in issues} == {user.id}
    assert _receipts(db_session, wo.id) == []


def test_reconcile_job_completes_a_laser_job_whose_tie_is_already_consumed(db_session: Session):
    user = make_user(db_session)
    _part, wo, op, _wc = _finished_job(db_session, user=user, suffix="DONE")
    wo.work_order_type = WorkOrderType.LASER_CUTTING.value
    wo.part_id = None
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 4
    sheet = Part(
        part_number=f"DR-SHEET-{_next()}",
        name="consumed sheet",
        part_type="raw_material",
        unit_of_measure="each",
        is_active=True,
        company_id=user.company_id,
    )
    db_session.add(sheet)
    db_session.flush()
    db_session.add(
        WorkOrderMaterialAllocation(
            company_id=user.company_id,
            work_order_id=wo.id,
            work_order_operation_id=op.id,
            part_id=sheet.id,
            source=AllocationSource.NEST,
            status=AllocationStatus.OPEN,
            qty_per_run=1.0,
            qty_planned=4.0,
            unit_of_measure="each",
            qty_consumed=4.0,
        )
    )
    db_session.commit()

    result = reconcile_open_work_orders(db_session, COMPANY_A)
    assert result["committed"] is True
    db_session.expire_all()
    assert db_session.get(WorkOrder, wo.id).status == WorkOrderStatus.COMPLETE
    issues = (
        db_session.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == COMPANY_A,
            InventoryTransaction.part_id == sheet.id,
            InventoryTransaction.transaction_type == TransactionType.ISSUE,
        )
        .all()
    )
    assert issues == []


def _arm_backflush_with_component(db: Session, part: Part, wo: WorkOrder) -> Part:
    part.backflush_components = True
    component = Part(
        part_number=f"DR-COMP-{_next()}",
        name="backflush component",
        part_type="raw_material",
        unit_of_measure="each",
        is_active=True,
        company_id=part.company_id,
    )
    db.add(component)
    db.flush()
    bom = BOM(part_id=part.id, revision="A", is_active=True, company_id=part.company_id)
    db.add(bom)
    db.flush()
    db.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=component.id,
            item_number=10,
            quantity=1.0,
            item_type="buy",
            line_type="component",
            unit_of_measure="each",
            company_id=part.company_id,
        )
    )
    wo.bom_id = bom.id
    return component


def test_reconcile_job_withholds_a_zero_good_job_whose_operation_scrap_still_backflushes(db_session: Session):
    user = make_user(db_session)
    part, wo, op, _wc = _finished_job(db_session, user=user, suffix="SCRAP")
    _arm_backflush_with_component(db_session, part, wo)
    wo.quantity_complete = 0
    wo.quantity_scrapped = 0
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 0
    op.quantity_scrapped = 4
    op.quantity_short_declared = 4
    db_session.commit()

    reconcile_open_work_orders(db_session, COMPANY_A)
    db_session.expire_all()
    stored = db_session.get(WorkOrder, wo.id)
    assert stored.status != WorkOrderStatus.COMPLETE
    assert float(stored.quantity_complete or 0) == 0
    assert _receipts(db_session, wo.id) == []


def test_reconcile_job_completes_a_scrap_only_job_with_no_surviving_backflush_demand(db_session: Session):
    user = make_user(db_session)
    part, wo, op, _wc = _finished_job(db_session, user=user, suffix="NOBOM")
    part.backflush_components = True
    wo.quantity_complete = 0
    wo.quantity_scrapped = 0
    op.status = OperationStatus.COMPLETE
    op.quantity_complete = 0
    op.quantity_scrapped = 4
    op.quantity_short_declared = 4
    db_session.commit()

    result = reconcile_open_work_orders(db_session, COMPANY_A)
    assert result["committed"] is True
    db_session.expire_all()
    stored = db_session.get(WorkOrder, wo.id)
    assert stored.status == WorkOrderStatus.COMPLETE
    assert float(stored.quantity_complete or 0) == 0
    assert _receipts(db_session, wo.id) == []
    issues = (
        db_session.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == COMPANY_A,
            InventoryTransaction.reference_id == wo.id,
            InventoryTransaction.transaction_type == TransactionType.ISSUE,
        )
        .all()
    )
    assert issues == []
