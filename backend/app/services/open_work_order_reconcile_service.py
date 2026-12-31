"""Off-request reconcile of open work orders from durable completion evidence.

``GET /shop-floor/dashboard`` used to run this scan on every 200. The dashboard
now reads stored state only. This module is the worker-side caller of the ONE
reconcile implementation, ``reconcile_work_orders_from_completion_evidence``:
it does not copy the promotion rule.

The job is a system actor. Status-change audit rows use ``user_id`` NULL and
``extra_data.actor = "reconcile_worker"``. Finished-goods receipts still need a
``created_by`` (the ledger column is NOT NULL), so inventory and cost rollup are
attributed to the user on that work order's own contributing time entry — the
person whose labor the evidence records — never to whoever happened to open a
screen, and never to a user taken from a different work order in the same pass.

A completion whose receipt cannot be attributed is not committed. The next pass
retries it. A work order that is already COMPLETE or CLOSED and still has no
finished-goods receipt is retried on a later pass once its own labor names a user.

DRAFT work orders are not loaded. The promotion rule itself also refuses to
promote a DRAFT or terminal work order.
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.core.cache import invalidate_work_centers_cache
from app.models.inventory import InventoryTransaction, TransactionType
from app.models.time_entry import TimeEntry
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.audit_service import AuditService
from app.services.completion_cost_service import apply_completion_cost_rollup, rollup_labor_hours_from_evidence
from app.services.completion_inventory_service import apply_completion_inventory_effects
from app.services.completion_quality_service import record_reconcile_labor_data_quality
from app.services.completion_signal_service import record_parent_children_complete
from app.services.labor_cost_service import is_labor_cost_rollup_enabled
from app.services.operational_event_service import OperationalEventService
from app.services.quality_gate_service import record_reconcile_inspection_exception
from app.services.scheduling_service import SchedulingService
from app.services.work_order_state_service import (
    StatusTransition,
    find_parent_to_advance,
    is_batch_pool_work_order,
    is_laser_dispatch_work_order,
    reconcile_work_orders_from_completion_evidence,
    report_reconcile_leg_failure,
)

logger = logging.getLogger(__name__)

RECONCILE_WORKER_ACTOR = "reconcile_worker"
OPEN_RECONCILE_STATUSES = (
    WorkOrderStatus.RELEASED,
    WorkOrderStatus.IN_PROGRESS,
    WorkOrderStatus.ON_HOLD,
)
RECEIPT_RETRY_STATUSES = (
    WorkOrderStatus.COMPLETE,
    WorkOrderStatus.CLOSED,
)


def reconcile_open_work_orders(db: Session, company_id: int) -> dict:
    """Reconcile every open work order of one company and commit the result.

    Returns counts for the worker job result. A version race or a poisoned
    session rolls the company's pass back; the next run retries. One company's
    failure is the caller's to isolate.
    """
    work_orders = (
        db.query(WorkOrder)
        .options(selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest))
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.status.in_(OPEN_RECONCILE_STATUSES),
        )
        .order_by(WorkOrder.id.asc())
        .all()
    )
    transitions: list[StatusTransition] = []
    changed = reconcile_work_orders_from_completion_evidence(db, work_orders, transitions)
    withheld = _withhold_completions_without_labor(db, company_id, work_orders, transitions)
    retried = 0
    if changed or withheld:
        users_by_work_order = _evidence_users_by_work_order(db, company_id, transitions)
        _audit_transitions(db, company_id, transitions)
        _emit_events(db, company_id, transitions, users_by_work_order)
        _refresh_scheduling(db, company_id, transitions)
        _apply_inventory(db, company_id, work_orders, transitions, users_by_work_order)
        _apply_cost(db, company_id, work_orders, transitions, users_by_work_order)
    retried = _retry_missing_completion_effects(db, company_id)
    if not changed and not withheld and not retried:
        return {"work_orders": len(work_orders), "transitions": 0, "committed": False}
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        db.expire_all()
        logger.exception("Open work-order reconcile commit failed for company %s", company_id)
        return {"work_orders": len(work_orders), "transitions": len(transitions), "committed": False}

    if any(wc for tr in transitions for wc in tr.work_center_ids):
        invalidate_work_centers_cache()
    return {
        "work_orders": len(work_orders),
        "transitions": len(transitions),
        "committed": True,
        "receipts_retried": retried,
        "completions_withheld": withheld,
    }


def _evidence_users_by_work_order(db: Session, company_id: int, transitions: list[StatusTransition]) -> dict[int, int]:
    """Map each work order in this pass to the user on its own earliest labor row."""
    entry_ids_by_work_order: dict[int, list[int]] = {}
    for transition in transitions:
        work_order_id = transition.work_order_id or (
            transition.resource_id if transition.resource_type == "work_order" else None
        )
        if work_order_id is None:
            continue
        entry_ids_by_work_order.setdefault(work_order_id, []).extend(transition.time_entry_ids)
    users: dict[int, int] = {}
    for work_order_id, entry_ids in entry_ids_by_work_order.items():
        user_id = _labor_user_id(db, company_id, work_order_id, entry_ids)
        if user_id is not None:
            users[work_order_id] = user_id
    return users


def _labor_user_id(
    db: Session, company_id: int, work_order_id: int, entry_ids: Optional[list[int]] = None
) -> Optional[int]:
    query = db.query(TimeEntry.user_id).filter(
        TimeEntry.company_id == company_id,
        TimeEntry.work_order_id == work_order_id,
    )
    if entry_ids:
        query = query.filter(TimeEntry.id.in_(entry_ids))
    row = query.order_by(TimeEntry.id.asc()).first()
    if row is None and entry_ids:
        row = (
            db.query(TimeEntry.user_id)
            .filter(TimeEntry.company_id == company_id, TimeEntry.work_order_id == work_order_id)
            .order_by(TimeEntry.id.asc())
            .first()
        )
    return int(row[0]) if row is not None else None


def _withhold_completions_without_labor(
    db: Session,
    company_id: int,
    work_orders: list[WorkOrder],
    transitions: list[StatusTransition],
) -> int:
    """Undo a work-order completion that has no labor user to own the receipt.

    The status change is not committed. Operations this pass finished stay
    finished; the next pass completes the work order once its labor names a user.
    """
    by_id = {work_order.id: work_order for work_order in work_orders}
    kept: list[StatusTransition] = []
    withheld = 0
    for transition in transitions:
        if transition.resource_type != "work_order" or transition.new_status != WorkOrderStatus.COMPLETE.value:
            kept.append(transition)
            continue
        user_id = _labor_user_id(db, company_id, transition.resource_id, transition.time_entry_ids)
        if user_id is not None:
            kept.append(transition)
            continue
        work_order = by_id.get(transition.resource_id)
        if work_order is not None and transition.old_status:
            work_order.status = WorkOrderStatus(transition.old_status)
        withheld += 1
        logger.error(
            "Reconcile job withheld completion of work order %s for company %s: no labor user to attribute the finished-goods receipt",
            transition.resource_id,
            company_id,
        )
    transitions[:] = kept
    return withheld


def _audit_transitions(db: Session, company_id: int, transitions: list[StatusTransition]) -> None:
    if not transitions:
        return
    try:
        audit = AuditService(db, user=None, company_id=company_id)
        for tr in transitions:
            audit.log_status_change(
                resource_type=tr.resource_type,
                resource_id=tr.resource_id,
                resource_identifier=tr.resource_identifier or str(tr.resource_id),
                old_status=tr.old_status or "",
                new_status=tr.new_status,
                description=(
                    f"Reconciled {tr.resource_type} "
                    f"{tr.resource_identifier or tr.resource_id} to {tr.new_status} "
                    "from durable completion evidence"
                ),
                extra_data={
                    "source": "reconcile_job",
                    "actor": RECONCILE_WORKER_ACTOR,
                    "work_order_number": tr.work_order_number,
                    "time_entry_ids": tr.time_entry_ids,
                    **tr.extra_data,
                },
            )
            if tr.resource_type == "work_order_operation":
                record_reconcile_inspection_exception(db, operation_id=tr.resource_id, audit=audit, user=None)
    except Exception as exc:
        report_reconcile_leg_failure(logger, "audit", exc, company_id=company_id, user=None, transitions=transitions)


def _emit_events(
    db: Session,
    company_id: int,
    transitions: list[StatusTransition],
    users_by_work_order: dict[int, int],
) -> None:
    if not transitions:
        return
    try:
        event_service = OperationalEventService(db)
        for tr in transitions:
            event_type = "operation_completed" if tr.resource_type == "work_order_operation" else "work_order_completed"
            work_order_id = tr.work_order_id or (tr.resource_id if tr.resource_type == "work_order" else None)
            try:
                event_service.emit(
                    company_id=company_id,
                    event_type=event_type,
                    source_module="reconcile_job",
                    entity_type=tr.resource_type,
                    entity_id=tr.resource_id,
                    work_order_id=tr.work_order_id,
                    operation_id=tr.resource_id if tr.resource_type == "work_order_operation" else None,
                    user_id=users_by_work_order.get(work_order_id) if work_order_id is not None else None,
                    severity="info",
                    event_payload={
                        "work_order_number": tr.work_order_number,
                        "source": "reconcile_job",
                        "actor": RECONCILE_WORKER_ACTOR,
                        "time_entry_ids": tr.time_entry_ids,
                    },
                )
            except ValueError:
                continue
        completed_wo_ids = {tr.resource_id for tr in transitions if tr.resource_type == "work_order"}
        if not completed_wo_ids:
            return
        audit = AuditService(db, user=None, company_id=company_id)
        children = (
            db.query(WorkOrder)
            .filter(
                WorkOrder.id.in_(completed_wo_ids),
                WorkOrder.company_id == company_id,
                WorkOrder.is_deleted == False,  # noqa: E712
                WorkOrder.parent_work_order_id.isnot(None),
            )
            .all()
        )
        for child in children:
            parent = find_parent_to_advance(db, child, company_id)
            if parent is not None:
                record_parent_children_complete(
                    db,
                    parent_work_order=parent,
                    child_work_order=child,
                    company_id=company_id,
                    user_id=users_by_work_order.get(child.id),
                    audit=audit,
                    source="reconcile_job",
                )
    except Exception as exc:
        report_reconcile_leg_failure(logger, "events", exc, company_id=company_id, user=None, transitions=transitions)


def _refresh_scheduling(db: Session, company_id: int, transitions: list[StatusTransition]) -> None:
    work_center_ids = sorted({wc for tr in transitions for wc in tr.work_center_ids if wc})
    if not work_center_ids:
        return
    try:
        SchedulingService(db, company_id).update_availability_rates(
            work_center_ids=work_center_ids, horizon_days=90, commit=False
        )
    except Exception as exc:
        report_reconcile_leg_failure(
            logger, "scheduling", exc, company_id=company_id, user=None, transitions=transitions
        )


def _apply_inventory(
    db: Session,
    company_id: int,
    work_orders: list[WorkOrder],
    transitions: list[StatusTransition],
    users_by_work_order: dict[int, int],
) -> None:
    completed_wo_ids = {tr.resource_id for tr in transitions if tr.resource_type == "work_order"}
    if not completed_wo_ids:
        return
    try:
        audit = AuditService(db, user=None, company_id=company_id)
        for work_order in work_orders:
            if work_order.id not in completed_wo_ids:
                continue
            user_id = users_by_work_order.get(work_order.id)
            if user_id is None:
                continue
            apply_completion_inventory_effects(db, work_order, user_id=user_id, company_id=company_id, audit=audit)
    except Exception as exc:
        report_reconcile_leg_failure(
            logger, "inventory_effects", exc, company_id=company_id, user=None, transitions=transitions
        )


def _apply_cost(
    db: Session,
    company_id: int,
    work_orders: list[WorkOrder],
    transitions: list[StatusTransition],
    users_by_work_order: dict[int, int],
) -> None:
    completed_wo_ids = {tr.resource_id for tr in transitions if tr.resource_type == "work_order"}
    if not completed_wo_ids:
        return
    try:
        with db.begin_nested():
            rollup_enabled = is_labor_cost_rollup_enabled(company_id, db=db)
        audit = AuditService(db, user=None, company_id=company_id)
        for work_order in work_orders:
            if work_order.id not in completed_wo_ids:
                continue
            user_id = users_by_work_order.get(work_order.id)
            if rollup_enabled and user_id is not None:
                rollup_labor_hours_from_evidence(db, work_order)
                apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=user_id, audit=audit)
            record_reconcile_labor_data_quality(
                db, work_order=work_order, company_id=company_id, audit=audit, user=None
            )
    except Exception as exc:
        report_reconcile_leg_failure(
            logger, "cost_rollup", exc, company_id=company_id, user=None, transitions=transitions
        )


def _retry_missing_completion_effects(db: Session, company_id: int) -> int:
    """Apply a finished-goods receipt a previous pass could not attribute.

    A terminal work order is not loaded by the open-work reconcile, so a skipped
    receipt would otherwise never be retried. Laser dispatch pools and batch-pool
    children do not receive finished goods; they are left alone.
    """
    received_ids = {
        row[0]
        for row in db.query(InventoryTransaction.reference_id).filter(
            InventoryTransaction.company_id == company_id,
            InventoryTransaction.reference_type == "work_order",
            InventoryTransaction.transaction_type == TransactionType.RECEIVE,
            InventoryTransaction.reference_id.isnot(None),
        )
    }
    candidates = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.status.in_(RECEIPT_RETRY_STATUSES),
        )
        .order_by(WorkOrder.id.asc())
        .all()
    )
    missing = [
        work_order
        for work_order in candidates
        if work_order.id not in received_ids
        and float(work_order.quantity_complete or 0) > 0
        and not is_laser_dispatch_work_order(work_order)
        and not is_batch_pool_work_order(work_order)
    ]
    if not missing:
        return 0
    applied = 0
    try:
        with db.begin_nested():
            rollup_enabled = is_labor_cost_rollup_enabled(company_id, db=db)
        audit = AuditService(db, user=None, company_id=company_id)
        for work_order in missing:
            user_id = _labor_user_id(db, company_id, work_order.id)
            if user_id is None:
                continue
            apply_completion_inventory_effects(db, work_order, user_id=user_id, company_id=company_id, audit=audit)
            if rollup_enabled:
                rollup_labor_hours_from_evidence(db, work_order)
                apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=user_id, audit=audit)
            applied += 1
    except Exception as exc:
        report_reconcile_leg_failure(logger, "receipt_retry", exc, company_id=company_id, user=None, transitions=[])
        return 0
    return applied
