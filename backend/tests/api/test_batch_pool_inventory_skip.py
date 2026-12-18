"""A batch-pool child mints no finished goods, backflushes nothing, and is not planned."""

from datetime import date, timedelta

import pytest
from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.inventory import InventoryItem, InventoryTransaction, TransactionType
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus, WorkOrderType
from app.services.audit_service import AuditService
from app.services.completion_inventory_service import FINISHED_GOODS_LOCATION, apply_completion_inventory_effects
from app.services.mrp_service import MRPService

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_A = 1
_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _company(db: Session) -> None:
    if db.query(Company).filter(Company.id == COMPANY_A).first() is None:
        db.add(Company(id=COMPANY_A, name="Pool Co", slug="pool-co", is_active=True))
        db.commit()


def _user(db: Session) -> User:
    _company(db)
    n = _next()
    user = User(
        email=f"pool-{n}@co.test",
        employee_id=f"POL-{n:05d}",
        first_name="Pool",
        last_name="Skip",
        hashed_password="$2b$12$abcdefghijklmnopqrstuv",
        role=UserRole.ADMIN,
        is_active=True,
        company_id=COMPANY_A,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _part(db: Session, *, backflush: bool = False) -> Part:
    _company(db)
    n = _next()
    part = Part(
        part_number=f"POOL-{n}",
        name=f"Set {n}",
        part_type="assembly",
        unit_of_measure="each",
        standard_cost=5,
        backflush_components=backflush,
        is_active=True,
        company_id=COMPANY_A,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _pool_wo(db: Session, part: Part) -> WorkOrder:
    n = _next()
    wo = WorkOrder(
        work_order_number=f"POOL-WO-{n:05d}",
        part_id=part.id,
        work_order_type=WorkOrderType.BATCH_POOL.value,
        quantity_ordered=4,
        quantity_complete=4,
        status=WorkOrderStatus.COMPLETE,
        due_date=date.today() + timedelta(days=7),
        company_id=COMPANY_A,
        sequential_operations=False,
    )
    db.add(wo)
    db.commit()
    db.refresh(wo)
    return wo


def test_batch_pool_completion_skips_receipt_and_backflush(db_session: Session):
    user = _user(db_session)
    component = _part(db_session)
    stock = InventoryItem(
        part_id=component.id,
        location="RAW-A",
        warehouse="MAIN",
        quantity_on_hand=100,
        quantity_available=100,
        lot_number="POOL-RAW",
        unit_cost=2,
        status="available",
        is_active=True,
        company_id=COMPANY_A,
    )
    db_session.add(stock)
    parent = _part(db_session, backflush=True)
    bom = BOM(part_id=parent.id, revision="A", is_active=True, company_id=COMPANY_A)
    db_session.add(bom)
    db_session.flush()
    db_session.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=component.id,
            item_number=10,
            quantity=2,
            item_type="make",
            line_type="component",
            company_id=COMPANY_A,
        )
    )
    db_session.commit()
    wo = _pool_wo(db_session, parent)

    apply_completion_inventory_effects(
        db_session, wo, user_id=user.id, company_id=COMPANY_A, audit=AuditService(db_session, user)
    )
    db_session.commit()

    receipts = (
        db_session.query(InventoryTransaction)
        .filter(
            InventoryTransaction.reference_type == "work_order",
            InventoryTransaction.reference_id == wo.id,
            InventoryTransaction.transaction_type == TransactionType.RECEIVE,
        )
        .all()
    )
    issues = (
        db_session.query(InventoryTransaction)
        .filter(
            InventoryTransaction.reference_type == "work_order_backflush",
            InventoryTransaction.reference_id == wo.id,
        )
        .all()
    )
    fg = (
        db_session.query(InventoryItem)
        .filter(InventoryItem.part_id == parent.id, InventoryItem.location == FINISHED_GOODS_LOCATION)
        .all()
    )
    assert receipts == []
    assert issues == []
    assert fg == []
    db_session.refresh(stock)
    assert float(stock.quantity_on_hand) == 100


def test_mrp_does_not_explode_a_batch_pool_work_order(db_session: Session):
    _user(db_session)
    component = _part(db_session)
    parent = _part(db_session)
    bom = BOM(part_id=parent.id, revision="A", is_active=True, is_deleted=False, company_id=COMPANY_A)
    db_session.add(bom)
    db_session.flush()
    db_session.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=component.id,
            item_number=10,
            quantity=2,
            item_type="make",
            line_type="component",
            company_id=COMPANY_A,
        )
    )
    wo = WorkOrder(
        work_order_number="POOL-MRP-1",
        part_id=parent.id,
        work_order_type=WorkOrderType.BATCH_POOL.value,
        quantity_ordered=4,
        quantity_complete=0,
        status=WorkOrderStatus.DRAFT,
        due_date=date.today() + timedelta(days=7),
        company_id=COMPANY_A,
    )
    db_session.add(wo)
    db_session.commit()

    planner = MRPService(db_session, COMPANY_A)
    requirements = planner.get_work_order_requirements(date.today() + timedelta(days=90))
    assert requirements == []
