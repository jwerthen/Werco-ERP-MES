#!/usr/bin/env python3
"""Cloud-agent demo extras on top of scripts.seed_data.

Adds overdue / blocked work orders and a few NCRs so UI work has realistic
fixtures. Idempotent: keyed by work-order / NCR numbers. Safe only against a
local throwaway database (same guards as seed_data).
"""

from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta

# Allow running as a file path from scripts/cloud-agent/.
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from sqlalchemy import text  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.database import SessionLocal  # noqa: E402
from app.models.part import Part  # noqa: E402
from app.models.quality import (  # noqa: E402
    NCRDisposition,
    NCRSource,
    NCRStatus,
    NonConformanceReport,
)
from app.models.user import User  # noqa: E402
from app.models.work_center import WorkCenter  # noqa: E402
from app.models.work_order import (  # noqa: E402
    OperationStatus,
    WorkOrder,
    WorkOrderOperation,
    WorkOrderStatus,
)
from app.models.work_order_blocker import (  # noqa: E402
    WorkOrderBlocker,
    WorkOrderBlockerCategory,
    WorkOrderBlockerSeverity,
    WorkOrderBlockerStatus,
)


def _refuse_if_remote() -> None:
    allow = os.getenv("SEED_ALLOW_PRODUCTION", "").strip().lower() in ("1", "true", "yes")
    if (settings.ENVIRONMENT == "production" or settings.is_supabase_database) and not allow:
        raise SystemExit(
            "Refusing cloud-agent seed extras against production/Supabase. "
            "Use the local throwaway Postgres only."
        )


def _get_or_create_wo(db, company_id: int, number: str, data: dict) -> WorkOrder:
    existing = (
        db.query(WorkOrder)
        .filter(WorkOrder.company_id == company_id, WorkOrder.work_order_number == number)
        .first()
    )
    if existing:
        return existing
    wo = WorkOrder(company_id=company_id, work_order_number=number, **data)
    db.add(wo)
    db.flush()
    return wo


def _ensure_ops(
    db,
    company_id: int,
    wo: WorkOrder,
    ops: list[tuple[int, int, str, OperationStatus]],
) -> None:
    for seq, wc_id, name, status in ops:
        existing = (
            db.query(WorkOrderOperation)
            .filter(
                WorkOrderOperation.company_id == company_id,
                WorkOrderOperation.work_order_id == wo.id,
                WorkOrderOperation.sequence == seq,
            )
            .first()
        )
        if existing:
            continue
        db.add(
            WorkOrderOperation(
                company_id=company_id,
                work_order_id=wo.id,
                work_center_id=wc_id,
                sequence=seq,
                operation_number=f"OP{seq}",
                name=name,
                status=status,
                setup_time_hours=0.25,
                run_time_hours=1.0,
            )
        )


def _get_or_create_ncr(db, company_id: int, number: str, data: dict) -> NonConformanceReport:
    existing = (
        db.query(NonConformanceReport)
        .filter(
            NonConformanceReport.company_id == company_id,
            NonConformanceReport.ncr_number == number,
        )
        .first()
    )
    if existing:
        return existing
    ncr = NonConformanceReport(company_id=company_id, ncr_number=number, **data)
    db.add(ncr)
    db.flush()
    return ncr


def _get_or_create_blocker(db, company_id: int, wo_id: int, title: str, data: dict) -> None:
    existing = (
        db.query(WorkOrderBlocker)
        .filter(
            WorkOrderBlocker.company_id == company_id,
            WorkOrderBlocker.work_order_id == wo_id,
            WorkOrderBlocker.title == title,
        )
        .first()
    )
    if existing:
        return
    db.add(WorkOrderBlocker(company_id=company_id, work_order_id=wo_id, title=title, **data))


def main() -> None:
    _refuse_if_remote()
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.email == "admin@werco.com").first()
        if not admin:
            raise SystemExit("seed_data has not run yet (admin@werco.com missing)")
        company_id = admin.company_id

        part = (
            db.query(Part)
            .filter(Part.company_id == company_id, Part.part_number == "WERCO-001")
            .first()
        )
        if not part:
            raise SystemExit("seed_data parts missing")

        fab = (
            db.query(WorkCenter)
            .filter(WorkCenter.company_id == company_id, WorkCenter.code == "FAB-01")
            .first()
        )
        cnc = (
            db.query(WorkCenter)
            .filter(WorkCenter.company_id == company_id, WorkCenter.code == "CNC-01")
            .first()
        )
        if not fab or not cnc:
            raise SystemExit("seed_data work centers missing")

        released = {
            "released_by": admin.id,
            "released_at": datetime.utcnow() - timedelta(days=10),
        }

        # Overdue released job (due yesterday).
        late_wo = _get_or_create_wo(
            db,
            company_id,
            "WO-CLOUD-LATE-001",
            {
                "part_id": part.id,
                "quantity_ordered": 8,
                "status": WorkOrderStatus.IN_PROGRESS,
                "priority": 1,
                "customer_name": "LateCo",
                "customer_po": "PO-LATE-1",
                "due_date": date.today() - timedelta(days=1),
                "lot_number": "LOT-LATE",
                "created_by": admin.id,
                **released,
            },
        )
        _ensure_ops(
            db,
            company_id,
            late_wo,
            [
                (10, fab.id, "Cut Blank", OperationStatus.COMPLETE),
                (20, cnc.id, "Machine Features", OperationStatus.IN_PROGRESS),
                (30, fab.id, "Deburr", OperationStatus.PENDING),
            ],
        )

        # On-hold job with an open material blocker.
        blocked_wo = _get_or_create_wo(
            db,
            company_id,
            "WO-CLOUD-BLOCKED-001",
            {
                "part_id": part.id,
                "quantity_ordered": 12,
                "status": WorkOrderStatus.ON_HOLD,
                "priority": 2,
                "customer_name": "HoldCo",
                "customer_po": "PO-HOLD-1",
                "due_date": date.today() + timedelta(days=2),
                "lot_number": "LOT-HOLD",
                "created_by": admin.id,
                **released,
            },
        )
        _ensure_ops(
            db,
            company_id,
            blocked_wo,
            [
                (10, fab.id, "Cut Blank", OperationStatus.ON_HOLD),
                (20, cnc.id, "Machine Features", OperationStatus.PENDING),
            ],
        )
        db.flush()
        hold_op = (
            db.query(WorkOrderOperation)
            .filter(
                WorkOrderOperation.work_order_id == blocked_wo.id,
                WorkOrderOperation.sequence == 10,
            )
            .first()
        )
        _get_or_create_blocker(
            db,
            company_id,
            blocked_wo.id,
            "Waiting on steel plate RAW-001",
            {
                "operation_id": hold_op.id if hold_op else None,
                "category": WorkOrderBlockerCategory.MATERIAL_MISSING.value,
                "severity": WorkOrderBlockerSeverity.HIGH.value,
                "status": WorkOrderBlockerStatus.OPEN.value,
                "note": "Cloud-agent seed: material shortage for UI demos.",
                "reported_by": admin.id,
            },
        )

        # NCRs for the quality board.
        _get_or_create_ncr(
            db,
            company_id,
            "NCR-CLOUD-001",
            {
                "part_id": part.id,
                "work_order_id": late_wo.id,
                "quantity_affected": 2.0,
                "quantity_rejected": 1.0,
                "source": NCRSource.IN_PROCESS,
                "status": NCRStatus.OPEN,
                "disposition": NCRDisposition.PENDING,
                "title": "Hole diameter oversize on OP20",
                "description": "Cloud-agent seed NCR: measured 10.4 mm vs 10.0 ±0.1.",
                "specification": "Drawing hole Ø10.0 ±0.1",
                "actual_value": "10.4 mm",
                "required_value": "10.0 ±0.1 mm",
                "detected_by": admin.id,
            },
        )
        _get_or_create_ncr(
            db,
            company_id,
            "NCR-CLOUD-002",
            {
                "part_id": part.id,
                "work_order_id": blocked_wo.id,
                "quantity_affected": 1.0,
                "quantity_rejected": 1.0,
                "source": NCRSource.FINAL_INSPECTION,
                "status": NCRStatus.UNDER_REVIEW,
                "disposition": NCRDisposition.REWORK,
                "title": "Weld undercut at joint A",
                "description": "Cloud-agent seed NCR: undercut exceeds visual criteria.",
                "detected_by": admin.id,
            },
        )
        _get_or_create_ncr(
            db,
            company_id,
            "NCR-CLOUD-003",
            {
                "part_id": part.id,
                "quantity_affected": 5.0,
                "quantity_rejected": 5.0,
                "source": NCRSource.INCOMING_INSPECTION,
                "status": NCRStatus.CLOSED,
                "disposition": NCRDisposition.RETURN_TO_VENDOR,
                "title": "Incoming plate out of flatness",
                "description": "Cloud-agent seed NCR: closed RMA example.",
                "supplier_name": "Acme Steel Supply",
                "detected_by": admin.id,
                "closed_by": admin.id,
                "closed_date": date.today(),
            },
        )

        # Keep serial sequences ahead of explicit ids if any were used.
        for table in ("work_orders", "work_order_operations", "ncrs", "work_order_blockers"):
            if db.bind.dialect.name == "postgresql":
                db.execute(
                    text(
                        f"""
                        SELECT setval(
                            pg_get_serial_sequence('{table}', 'id'),
                            GREATEST((SELECT COALESCE(MAX(id), 1) FROM {table}), 1),
                            true
                        )
                        """
                    )
                )

        db.commit()
        print("Cloud-agent demo extras ready (late/blocked WOs + NCRs).")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
