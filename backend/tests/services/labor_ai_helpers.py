"""Synthetic shop history for the Labor AI learner tests (invented names only; repo is public)."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.part import Part
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType

NOW = datetime(2026, 12, 4, 23, 0)  # naive UTC
_seq = itertools.count(1)


def ensure_company(db: Session, company_id: int) -> None:
    if db.query(Company).filter(Company.id == company_id).first() is None:
        db.add(Company(id=company_id, name=f"Shop {company_id}", slug=f"shop-{company_id}", is_active=True))
        db.flush()


class History:
    """Builds completed operations and their labor entries for one company."""

    def __init__(self, db: Session, company_id: int = 1):
        self.db = db
        self.company_id = company_id
        ensure_company(db, company_id)

    def user(self, role: UserRole = UserRole.OPERATOR) -> User:
        n = next(_seq)
        user = User(
            email=f"op{n}-{self.company_id}@example.test",
            employee_id=f"E{self.company_id}-{n}",
            first_name="Test",
            last_name=f"Operator{n}",
            hashed_password="x",
            role=role,
            is_active=True,
            company_id=self.company_id,
        )
        self.db.add(user)
        self.db.flush()
        return user

    def work_center(self, kind: str = "welding", name: Optional[str] = None) -> WorkCenter:
        n = next(_seq)
        wc = WorkCenter(
            code=f"WC{n}",
            name=name or f"{kind.title()} cell {n}",
            work_center_type=kind,
            is_active=True,
            company_id=self.company_id,
        )
        self.db.add(wc)
        self.db.flush()
        return wc

    def part(self) -> Part:
        n = next(_seq)
        part = Part(
            part_number=f"TP-{n}",
            name=f"Test bracket {n}",
            part_type="manufactured",
            unit_of_measure="each",
            is_active=True,
            company_id=self.company_id,
        )
        self.db.add(part)
        self.db.flush()
        return part

    def work_order(self, part: Optional[Part] = None, *, status=WorkOrderStatus.COMPLETE, qty: float = 1) -> WorkOrder:
        wo = WorkOrder(
            work_order_number=f"WO-T{next(_seq)}",
            part_id=part.id if part is not None else None,
            # A part-less work order is a laser one (ck_work_orders_part_required_unless_laser).
            work_order_type=WorkOrderType.PRODUCTION if part is not None else WorkOrderType.LASER_CUTTING,
            quantity_ordered=qty,
            status=status,
            priority=2,
            company_id=self.company_id,
        )
        self.db.add(wo)
        self.db.flush()
        return wo

    def operation(
        self,
        wo: WorkOrder,
        wc: WorkCenter,
        *,
        number: str = "10",
        sequence: int = 10,
        name: str = "Weld",
        qty: float = 1,
        scrap: float = 0,
        end: Optional[datetime] = NOW - timedelta(days=1),
        completed_by: Optional[User] = None,
        status=OperationStatus.COMPLETE,
        component_part: Optional[Part] = None,
        **extra,
    ) -> WorkOrderOperation:
        op = WorkOrderOperation(
            work_order_id=wo.id,
            work_center_id=wc.id,
            sequence=sequence,
            operation_number=number,
            name=name,
            status=status,
            quantity_complete=qty if status == OperationStatus.COMPLETE else 0,
            quantity_scrapped=scrap,
            actual_end=end if status == OperationStatus.COMPLETE else None,
            completed_by=completed_by.id if completed_by is not None else None,
            component_part_id=component_part.id if component_part is not None else None,
            company_id=self.company_id,
            **extra,
        )
        self.db.add(op)
        self.db.flush()
        return op

    def nest(
        self,
        op: WorkOrderOperation,
        *,
        cnc: Optional[str] = "1234",
        material: Optional[str] = "304 SS",
        thickness: Optional[str] = "0.25",
        sheet: Optional[str] = "144x60",
        file_name: Optional[str] = None,
        planned_runs: int = 1,
    ) -> LaserNest:
        package = LaserNestPackage(package_name=f"pkg-{next(_seq)}", company_id=self.company_id)
        self.db.add(package)
        self.db.flush()
        nest = LaserNest(
            package_id=package.id,
            nest_name=f"nest-{next(_seq)}",
            cnc_number=cnc,
            cnc_file_name=file_name,
            material=material,
            thickness=thickness,
            sheet_size=sheet,
            planned_runs=planned_runs,
            work_order_operation_id=op.id,
            company_id=self.company_id,
        )
        self.db.add(nest)
        self.db.flush()
        return nest

    def entry(
        self,
        user: User,
        op: Optional[WorkOrderOperation],
        start: datetime,
        hours: Optional[float],
        *,
        entry_type: TimeEntryType = TimeEntryType.RUN,
        source: Optional[str] = "kiosk",
        clock_out_source: Optional[str] = None,
        produced: float = 0,
        scrapped: float = 0,
        wc: Optional[WorkCenter] = None,
        **extra,
    ) -> TimeEntry:
        entry = TimeEntry(
            user_id=user.id,
            work_order_id=op.work_order_id if op is not None else None,
            operation_id=op.id if op is not None else None,
            work_center_id=wc.id if wc is not None else (op.work_center_id if op is not None else None),
            entry_type=entry_type,
            clock_in=start,
            clock_out=start + timedelta(hours=hours) if hours is not None else None,
            duration_hours=hours,
            source=source,
            clock_out_source=clock_out_source,
            quantity_produced=produced,
            quantity_scrapped=scrapped,
            company_id=self.company_id,
            **extra,
        )
        self.db.add(entry)
        self.db.flush()
        return entry

    def job(
        self,
        wc: WorkCenter,
        user: User,
        start: datetime,
        hours: float,
        *,
        qty: float = 1,
        part: Optional[Part] = None,
        nest: Optional[dict] = None,
        number: str = "10",
        name: str = "Weld",
        **op_kwargs,
    ) -> WorkOrderOperation:
        """One completed operation with one RUN entry closed by its operator at completion."""
        wo = self.work_order(part, qty=max(qty, 1))
        end = start + timedelta(hours=hours)
        op = self.operation(wo, wc, number=number, name=name, qty=qty, end=end, completed_by=user, **op_kwargs)
        if nest is not None:
            self.nest(op, **nest)
        self.entry(user, op, start, hours, produced=qty)
        return op
