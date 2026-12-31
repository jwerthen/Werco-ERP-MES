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

A completion whose inventory effects need a ``created_by`` and has no labor user
is not committed. That includes a finished-goods receipt, a material tie that
still has quantity to consume, and an armed BOM backflush that still has
surviving demand to issue. An armed part with no surviving demand does not hold
the job open. A fully consumed tie does not hold the job open. The work order
stays open, with its pre-completion header restored, and the next pass retries
it. A laser pool, batch-pool child, or zero-quantity job with none of those
effects can complete without a labor user. Historical terminal work orders are
not rewritten.

DRAFT work orders are not loaded. The promotion rule itself also refuses to
promote a DRAFT or terminal work order.
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.core.cache import invalidate_work_centers_cache
from app.db.ledger_filter import LEDGER_QUANTITY_EPSILON
from app.models.part import Part
from app.models.time_entry import TimeEntry
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.audit_service import AuditService
from app.services.completion_cost_service import apply_completion_cost_rollup, rollup_labor_hours_from_evidence
from app.services.completion_inventory_service import (
    _component_already_issued,
    _resolve_backflush_demand,
    apply_completion_inventory_effects,
    backflush_net_issued_by_part,
    blocked_demand_refusal,
    net_consumed_quantity_for_allocation,
)
from app.services.completion_quality_service import record_reconcile_labor_data_quality
from app.services.completion_signal_service import record_parent_children_complete
from app.services.labor_cost_service import is_labor_cost_rollup_enabled
from app.services.material_consumption_service import _live_consumption_target, open_allocations_for_work_order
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
_HEADER_FIELDS = ("status", "actual_start", "actual_end", "quantity_complete", "current_operation_id")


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
    headers_before = {work_order.id: _header_snapshot(work_order) for work_order in work_orders}
    transitions: list[StatusTransition] = []
    changed = reconcile_work_orders_from_completion_evidence(db, work_orders, transitions)
    withheld = _withhold_completions_without_labor(db, company_id, work_orders, transitions, headers_before)
    if changed or withheld:
        users_by_work_order = _evidence_users_by_work_order(db, company_id, transitions)
        _audit_transitions(db, company_id, transitions)
        _emit_events(db, company_id, transitions, users_by_work_order)
        _refresh_scheduling(db, company_id, transitions)
        _apply_inventory(db, company_id, work_orders, transitions, users_by_work_order)
        _apply_cost(db, company_id, work_orders, transitions, users_by_work_order)
    if not changed and not withheld:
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
        "completions_withheld": withheld,
    }


def _header_snapshot(work_order: WorkOrder) -> dict:
    return {field: getattr(work_order, field) for field in _HEADER_FIELDS}


def _needs_finished_goods_receipt(work_order: WorkOrder) -> bool:
    """True when completion must write a finished-goods receipt with a ``created_by``."""
    if is_laser_dispatch_work_order(work_order) or is_batch_pool_work_order(work_order):
        return False
    return float(work_order.quantity_complete or 0) > 0


def _completion_needs_inventory_actor(db: Session, company_id: int, work_order: WorkOrder) -> bool:
    """True when completion would write an inventory row that needs ``created_by``.

    A finished-goods receipt is one such write. A material tie is another, but
    only while its remaining delta is positive: a fully consumed tie stays OPEN
    and the writers post nothing. An armed backflush on a production job is the
    third, and only while the writer's own demand check still has a positive
    issue delta. An armed part with no BOM, or whose demand is refused or
    already issued, posts nothing.
    """
    if _needs_finished_goods_receipt(work_order):
        return True
    if _tie_still_needs_consumption(db, company_id, work_order):
        return True
    return _backflush_still_needs_issue(db, company_id, work_order)


def _tie_still_needs_consumption(db: Session, company_id: int, work_order: WorkOrder) -> bool:
    """True when an OPEN tie would still post an ISSUE on completion."""
    operations = {operation.id: operation for operation in (work_order.operations or []) if operation.id is not None}
    for allocation in open_allocations_for_work_order(db, work_order.id, company_id):
        if allocation.work_order_operation_id is None:
            already = net_consumed_quantity_for_allocation(db, allocation_id=allocation.id, company_id=company_id)
            if float(allocation.qty_planned or 0) - already > LEDGER_QUANTITY_EPSILON:
                return True
            continue
        operation = operations.get(allocation.work_order_operation_id)
        target = _live_consumption_target(allocation, operation)
        if target - float(allocation.qty_consumed or 0) > LEDGER_QUANTITY_EPSILON:
            return True
    return False


def _backflush_still_needs_issue(db: Session, company_id: int, work_order: WorkOrder) -> bool:
    """True when the BOM backflush leg would still post an ISSUE on completion.

    Uses the writer's own demand resolution, refusal, legacy fence, and
    ``delta = target - posted`` test. The write wrapper is not called: it records
    refusal rows, and a withheld completion must not claim a completion happened.
    """
    if is_laser_dispatch_work_order(work_order) or is_batch_pool_work_order(work_order):
        return False
    part = work_order.part
    if part is None and work_order.part_id is not None:
        part = db.query(Part).filter(Part.id == work_order.part_id, Part.company_id == company_id).first()
    if part is None or not bool(getattr(part, "backflush_components", False)):
        return False
    allocations = open_allocations_for_work_order(db, work_order.id, company_id)
    resolution = _resolve_backflush_demand(db, work_order, company_id, allocations)
    refuses_leg, refused_part_ids = blocked_demand_refusal(resolution)
    if refuses_leg or not resolution.demand:
        return False
    nets = backflush_net_issued_by_part(
        db, work_order_id=work_order.id, company_id=company_id, part_ids=resolution.demand.keys()
    )
    for part_id, target in resolution.demand.items():
        if target <= LEDGER_QUANTITY_EPSILON or part_id in refused_part_ids:
            continue
        if _component_already_issued(db, work_order.id, part_id, company_id):
            continue
        if target - nets.get(part_id, 0.0) > LEDGER_QUANTITY_EPSILON:
            return True
    return False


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
    headers_before: dict[int, dict],
) -> int:
    """Undo a completion whose inventory effects have no labor user to own them.

    The header is restored to the pre-pass snapshot, so status, dates, quantity,
    and current operation stay unfinished together. Operations this pass finished
    stay finished. The next pass completes the work order once its labor names a
    user. A job whose completion writes no inventory row is left complete.
    """
    by_id = {work_order.id: work_order for work_order in work_orders}
    kept: list[StatusTransition] = []
    withheld = 0
    for transition in transitions:
        if transition.resource_type != "work_order" or transition.new_status != WorkOrderStatus.COMPLETE.value:
            kept.append(transition)
            continue
        work_order = by_id.get(transition.resource_id)
        user_id = _labor_user_id(db, company_id, transition.resource_id, transition.time_entry_ids)
        if (
            user_id is not None
            or work_order is None
            or not _completion_needs_inventory_actor(db, company_id, work_order)
        ):
            kept.append(transition)
            continue
        snapshot = headers_before.get(work_order.id)
        if snapshot is not None:
            for field, value in snapshot.items():
                setattr(work_order, field, value)
        withheld += 1
        logger.error(
            "Reconcile job withheld completion of work order %s for company %s: no labor user to attribute the inventory effects",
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
                # Withheld completions never reach here. A kept completion with no
                # labor user writes no inventory row, so there is no created_by to stamp.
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
