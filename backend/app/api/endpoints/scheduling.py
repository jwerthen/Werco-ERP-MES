from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.cache import invalidate_work_centers_cache
from app.core.queue import enqueue_job
from app.core.realtime import safe_broadcast
from app.core.websocket import (
    broadcast_dashboard_update,
    broadcast_shop_floor_update,
    broadcast_work_order_update,
)
from app.db.database import get_db
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.schemas.dispatch import DispatchChangeKind
from app.schemas.scheduling import (
    LoadChartDataPoint,
    LoadChartRequest,
    SchedulingConflict,
    SchedulingImpactApplyRequest,
    SchedulingImpactApplyResponse,
    SchedulingImpactRequest,
    SchedulingImpactResponse,
    SchedulingRunRequest,
    WorkingCalendarUpdate,
)
from app.services import dispatch_service, operation_work_center_move
from app.services.audit_service import AuditService
from app.services.material_readiness_service import (
    load_locked_material_readiness,
    material_start_date,
    validate_material_start,
)
from app.services.operational_event_service import OperationalEventService
from app.services.scheduling_impact_service import SchedulingImpactService
from app.services.scheduling_projection import (
    _build_daily_load_for_work_center,
    _operation_total_hours,
    _project_work_order_schedule,
    _projection_daily_load,
    projection_finish,
)
from app.services.scheduling_service import SchedulingService
from app.services.work_center_type_service import get_work_center_group
from app.services.work_order_state_service import (
    FINISHED_OPERATION_STATUSES,
    is_operation_finished,
    work_order_runs_operations_in_parallel,
)
from app.services.working_calendar_service import (
    audit_working_calendar_save,
    load_working_calendars,
    save_working_calendar,
    working_hours,
)

router = APIRouter()


@router.post("/impact-preview", response_model=SchedulingImpactResponse)
def preview_scheduling_impact(
    request: SchedulingImpactRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Calculate a signed proposal without changing schedules or creating preview records."""
    return SchedulingImpactService(db, company_id, current_user.id).preview(request)


@router.post("/impact-apply", response_model=SchedulingImpactApplyResponse)
def apply_scheduling_impact(
    request: SchedulingImpactApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Apply exactly the reviewed signed plan, rejecting changed state before any write."""
    result = SchedulingImpactService(db, company_id, current_user.id).apply(request.plan_token, audit)
    if not result["already_applied"]:
        for work_order_id in result["applied_work_order_ids"]:
            safe_broadcast(
                broadcast_work_order_update,
                work_order_id,
                {"event": "reviewed_schedule_applied"},
                company_id=company_id,
            )
        safe_broadcast(broadcast_dashboard_update, {"event": "reviewed_schedule_applied"}, company_id=company_id)
        center_ids = (
            db.query(WorkOrderOperation.work_center_id)
            .filter(
                WorkOrderOperation.company_id == company_id,
                WorkOrderOperation.work_order_id.in_(result["applied_work_order_ids"]),
            )
            .distinct()
            .all()
        )
        for (center_id,) in center_ids:
            safe_broadcast(
                broadcast_shop_floor_update, center_id, {"event": "reviewed_schedule_applied"}, company_id=company_id
            )

    return result


class ScheduleUpdate(BaseModel):
    scheduled_start: Optional[date] = None
    scheduled_end: Optional[date] = None


class WorkCenterUpdate(BaseModel):
    work_center_id: int


def _load_work_order_for_scheduling(db: Session, work_order_id: int, company_id: int) -> WorkOrder:
    """Load a schedulable work order, TENANT-SCOPED.

    ``company_id`` is not optional: without it these scheduling routes would
    happily reschedule (and reassign the work center of) another tenant's work
    order. A foreign id is indistinguishable from a missing one -> 404.
    """
    work_order = (
        db.query(WorkOrder)
        .options(joinedload(WorkOrder.operations))
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712 -- invariant 3: soft-deleted WOs must not be schedulable
        )
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")
    if not work_order.operations:
        raise HTTPException(status_code=400, detail="Work order has no operations")
    return work_order


def _get_current_operation(work_order: WorkOrder) -> Tuple[List[WorkOrderOperation], WorkOrderOperation]:
    operations = sorted(work_order.operations, key=lambda op: op.sequence)
    current_op = next((op for op in operations if not is_operation_finished(op.status)), None)
    if not current_op:
        raise HTTPException(status_code=400, detail="All operations are complete")
    return operations, current_op


def _resolve_work_center(db: Session, work_center_id: int, company_id: int) -> WorkCenter:
    """Resolve an ACTIVE work center in the caller's company. Foreign -> 404."""
    work_center = (
        db.query(WorkCenter)
        .filter(
            WorkCenter.id == work_center_id,
            WorkCenter.company_id == company_id,
            WorkCenter.is_active == True,  # noqa: E712
        )
        .first()
    )
    if not work_center:
        raise HTTPException(status_code=404, detail="Work center not found or inactive")
    return work_center


def _audit_schedule_value(value):
    """Normalize a schedule value for the audit diff.

    ``scheduled_start``/``scheduled_end`` are DateTime columns, so the OLD side
    of a snapshot is a ``datetime`` while the NEW side is the ``date`` the API
    accepted -- str()-serialized those can never compare equal, which would make
    every call log a format-artifact "change" and defeat ``log_update``'s
    genuine no-op self-suppression. One ISO form (midnight-anchored datetime)
    keeps the comparison honest in both directions: a same-day re-submit
    suppresses, a real time-of-day difference still surfaces.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return datetime.combine(value, time.min).isoformat()
    return str(value)


def _operation_audit_snapshot(operation: WorkOrderOperation) -> dict:
    """The five-key audit diff for the scheduling endpoints (invariant 2)."""
    return {
        "work_center_id": operation.work_center_id,
        "run_order": operation.run_order,
        "scheduled_start": _audit_schedule_value(operation.scheduled_start),
        "scheduled_end": _audit_schedule_value(operation.scheduled_end),
        "status": operation.status,
    }


def _lock_dispatch_order_if_move_requested(
    db: Session, company_id: int, requested_work_center_id: Optional[int]
) -> None:
    """Take the dispatch-order lock up front when a work-order schedule call MAY move its operation.

    The two work-order schedule routes row-lock the work order and every one of its
    operations ``FOR UPDATE`` (``load_locked_material_readiness``) before they know whether
    the call moves anything. Every other dispatch-order writer takes the advisory lock FIRST
    and then writes those same rows, so a schedule route taking it after its row locks
    closes a cycle Postgres breaks by aborting one side (``DeadlockDetected``: a failed request, the app-wide
    409 since the lost-lock-race handler). One
    lock order on every path: dispatch lock -> work order / operation row locks -> material
    row locks -> audit chain lock.

    Keyed on the REQUEST carrying a work center, not on the comparison with the current
    one: that comparison needs the operation read, and the read must follow the lock. A
    same-machine re-send therefore takes the lock too, which only serializes it briefly with
    the planners. A call with no work center can never move the operation and takes no lock,
    exactly as before. Call it before the work order is loaded, and exactly once: the move
    branch then only snapshots (``_snapshot_move``).
    """
    if requested_work_center_id:
        dispatch_service.acquire_dispatch_order_lock(db, company_id)


def _snapshot_move(
    db: Session, company_id: int, old_work_center_id: Optional[int], new_work_center_id: int
) -> Tuple[dispatch_service.QueueSnapshot, Dict[int, DispatchChangeKind]]:
    """Notice "before" snapshot of both queues for a machine move.

    The caller ALREADY HOLDS the dispatch-order lock: ``update_operation_work_center`` takes
    it once it knows the call is a move, and the two work-order schedule routes take it before
    their row locks (``_lock_dispatch_order_if_move_requested``). Called only when the work
    center really changes, and BEFORE ``clear_run_order_on_move`` or any other mutation, so the
    snapshot is the queue the floor was actually looking at.
    """
    before = dispatch_service.snapshot_queue_orders(db, company_id, [old_work_center_id, new_work_center_id])
    kinds: Dict[int, DispatchChangeKind] = {new_work_center_id: DispatchChangeKind.MOVED_IN}
    if old_work_center_id is not None:
        kinds[old_work_center_id] = DispatchChangeKind.MOVED_OUT
    return before, kinds


def _record_move(
    db: Session,
    company_id: int,
    actor: User,
    before: Optional[dispatch_service.QueueSnapshot],
    change_kind: Dict[int, DispatchChangeKind],
) -> List[int]:
    """Notice seam for a move; a no-op when the call did not move anything.

    The caller has already flushed (the audit write does), so the seam's
    after-snapshot sees the move without anything being expired.
    """
    if before is None:
        return []
    return dispatch_service.record_dispatch_change(db, company_id, actor, before, change_kind)


def _apply_work_order_schedule(
    work_order: WorkOrder,
    operations: List[WorkOrderOperation],
    current_op: WorkOrderOperation,
    scheduled_start: date,
    forward_schedule: bool = False,
    calendars: Optional[dict] = None,
    materials: Optional[dict] = None,
) -> Dict[str, Any]:
    try:
        projected_ops = _project_work_order_schedule(
            operations=operations,
            current_op=current_op,
            scheduled_start=scheduled_start,
            work_center_id=current_op.work_center_id,
            forward_schedule=forward_schedule,
            calendars=calendars,
            # Sequential operations OFF: forward-scheduled steps are not chained behind
            # lower-sequence steps at other work centers (2026-11-30).
            parallel=work_order_runs_operations_in_parallel(work_order),
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    current_projection = projected_ops[0]
    if materials is not None:
        validate_material_start(materials, current_projection["scheduled_start"])
    current_op.scheduled_start = current_projection["scheduled_start"]
    current_op.scheduled_end = current_projection["scheduled_end"]
    days_needed = (current_op.scheduled_end - current_op.scheduled_start).days + 1

    if work_order.status in [WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS]:
        if current_op.status == OperationStatus.PENDING:
            current_op.status = OperationStatus.READY

    scheduled_ops = [
        {
            "operation_id": current_op.id,
            "scheduled_start": current_op.scheduled_start.isoformat(),
            "scheduled_end": current_op.scheduled_end.isoformat(),
        }
    ]

    if forward_schedule:
        for projection in projected_ops[1:]:
            op = projection["operation"]
            op.scheduled_start = projection["scheduled_start"]
            op.scheduled_end = projection["scheduled_end"]
            scheduled_ops.append(
                {
                    "operation_id": op.id,
                    "scheduled_start": op.scheduled_start.isoformat(),
                    "scheduled_end": op.scheduled_end.isoformat(),
                }
            )
    else:
        for op in operations:
            if op.sequence <= current_op.sequence:
                continue
            op.scheduled_start = None
            op.scheduled_end = None

    work_center_ids = {op.work_center_id for op in operations if op.work_center_id}
    return {
        "days_needed": days_needed,
        "work_center_ids": list(work_center_ids),
        "scheduled_operations": scheduled_ops,
    }


def _find_earliest_capacity_date(
    db: Session,
    company_id: int,
    operation: WorkOrderOperation,
    operations: Optional[List[WorkOrderOperation]],
    work_center_id: int,
    start_date: Optional[date],
    horizon_days: int,
    forward_schedule: bool = False,
    parallel: bool = False,
) -> date:
    """Earliest start whose projection fits every touched work center's capacity.

    ``parallel`` is ``work_order_runs_operations_in_parallel(work_order)`` from the caller:
    a parallel work order's forward projection does not chain steps behind lower-sequence
    steps at other work centers (see ``_project_work_order_schedule``).
    """
    start = max(start_date or date.today(), date.today())
    wc = _resolve_work_center(db, work_center_id, company_id)
    calendars = load_working_calendars(db, company_id)
    rows = operations or [operation]
    center_ids = {work_center_id}
    if forward_schedule:
        center_ids.update(op.work_center_id for op in rows if not is_operation_finished(op.status))
    scheduled_ops = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_center_id.in_(center_ids),
            WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
            WorkOrderOperation.scheduled_start.isnot(None),
            WorkOrderOperation.work_order_id != operation.work_order_id,
        )
        .all()
    )
    loads = {
        center_id: _build_daily_load_for_work_center(
            [op for op in scheduled_ops if op.work_center_id == center_id], calendars
        )
        for center_id in center_ids
    }
    for offset in range(max(1, horizon_days)):
        try:
            projected = _project_work_order_schedule(
                rows,
                operation,
                start + timedelta(days=offset),
                work_center_id,
                forward_schedule,
                calendars,
                parallel=parallel,
            )
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        if projected[0]["scheduled_start"] >= start + timedelta(days=horizon_days) or projection_finish(
            projected
        ) >= start + timedelta(days=horizon_days):
            break
        candidate = {key: dict(value) for key, value in loads.items()}
        fits = True
        for projection in projected:
            center_id = projection["work_center_id"]
            for day, hours in _projection_daily_load(projection, calendars).items():
                total = candidate.setdefault(center_id, {}).get(day, 0) + hours
                candidate[center_id][day] = total
                if total > working_hours(calendars, center_id, day) + 0.000001:
                    fits = False
        if fits:
            return projected[0]["scheduled_start"]
    raise HTTPException(
        409,
        f"No available capacity for {wc.code} within {horizon_days} days. Adjust the working calendar or review a manual date.",
    )


def _broadcast_schedule_updates(
    work_order_id: int,
    operation_id: int,
    operation_work_center_id: Optional[int],
    work_center_ids: List[int],
    company_id: int,
) -> None:
    safe_broadcast(
        broadcast_work_order_update,
        work_order_id,
        {
            "event": "work_order_scheduled",
            "operation_id": operation_id,
            "work_center_id": operation_work_center_id,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_scheduled",
            "work_order_id": work_order_id,
            "operation_id": operation_id,
            "work_center_id": operation_work_center_id,
        },
        company_id=company_id,
    )
    for wc_id in work_center_ids:
        safe_broadcast(
            broadcast_shop_floor_update,
            wc_id,
            {
                "event": "work_order_scheduled",
                "work_order_id": work_order_id,
                "operation_id": operation_id,
            },
            company_id=company_id,
        )


@router.get("/work-orders")
def get_schedulable_work_orders(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    work_center_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get work orders for scheduling view (one row per WO with its current/first incomplete operation).

    Rows come back in the server's canonical planner order: ``WorkOrder.priority``,
    then ``due_date``, then ``work_order_number`` as a final deterministic
    tiebreak. The client renders this order verbatim (no client-side re-sort) --
    a per-machine dispatch rank is NOT a sort key on this cross-machine list.

    Each row carries the current operation's ``work_center_id`` /
    ``work_center_code`` plus ``run_order``: the gap-free display position
    (1..N) of the current operation within its work center's LIVE dispatch
    queue -- identical to the kiosk / shop-floor / Dispatch Board RUN chip --
    or null when the operation is unranked or not currently queued (e.g.
    pending or on hold). Positions are computed from each work center's FULL
    queue, never this endpoint's row set, so the number always matches the
    other surfaces. Advisory only: it never gates scheduling or a start.
    """
    query = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712 -- invariant 3: soft-deleted WOs must not list for scheduling
        )
        .options(
            joinedload(WorkOrder.part),
            joinedload(WorkOrder.operations).joinedload(WorkOrderOperation.work_center),
        )
        .filter(WorkOrder.status.in_([WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS, WorkOrderStatus.ON_HOLD]))
    )

    work_orders = query.order_by(WorkOrder.priority, WorkOrder.due_date, WorkOrder.work_order_number).all()

    # First pass: the Python-side filters (skip all-complete WOs, optional
    # current-op work-center filter), so run-order positions are computed over
    # the rows this endpoint actually emits.
    emitted: List[Tuple[WorkOrder, List[WorkOrderOperation], WorkOrderOperation]] = []
    for wo in work_orders:
        if not wo.operations:
            continue

        # Get operations sorted by sequence
        operations = sorted(wo.operations, key=lambda op: op.sequence)

        # Find current operation (first non-complete operation)
        current_op = None
        for op in operations:
            if not is_operation_finished(op.status):
                current_op = op
                break

        # If all complete, skip this work order
        if not current_op:
            continue

        # Filter by work center if specified
        if work_center_id and current_op.work_center_id != work_center_id:
            continue

        emitted.append((wo, operations, current_op))

    # Gap-free RUN rank, same contract as the shop-floor/kiosk payloads: the
    # position of the current operation within its work center's LIVE dispatch
    # queue (dispatch_service.queued_operations -- READY/IN_PROGRESS ops on
    # non-terminal WOs), None when unranked or not queued. Positions come from
    # each work center's FULL queue, never this endpoint's filtered row set, so
    # they always equal the kiosk/board RUN chips. One extra query over the
    # emitted rows' distinct work centers, no load options (only
    # run_order/work_center_id/id are read).
    run_positions: Dict[int, Optional[int]] = {}
    queue_work_center_ids = {op.work_center_id for _, _, op in emitted if op.work_center_id is not None}
    if queue_work_center_ids:
        queue_rows_by_wc: Dict[int, List[WorkOrderOperation]] = {}
        for queue_row in dispatch_service.queued_operations(db, company_id, sorted(queue_work_center_ids)):
            # Stable regroup: the global queue sort keys don't involve the work
            # center, so each bucket keeps its per-work-center canonical order.
            queue_rows_by_wc.setdefault(queue_row.work_center_id, []).append(queue_row)
        for wc_queue_rows in queue_rows_by_wc.values():
            run_positions.update(dispatch_service.display_positions(wc_queue_rows))

    result = []
    for wo, operations, current_op in emitted:
        # Calculate total remaining hours
        remaining_hours = sum(
            float(op.setup_time_hours or 0) + float(op.run_time_hours or 0)
            for op in operations
            if not is_operation_finished(op.status)
        )

        result.append(
            {
                "id": wo.id,
                "work_order_id": wo.id,
                "work_order_number": wo.work_order_number,
                "part_number": wo.part.part_number if wo.part else "",
                "part_name": wo.part.name if wo.part else "",
                "current_operation_id": current_op.id,
                "current_operation_name": current_op.name,
                "current_operation_number": current_op.operation_number,
                "current_operation_sequence": current_op.sequence,
                "work_center_id": current_op.work_center_id,
                "work_center_code": current_op.work_center.code if current_op.work_center else None,
                # Manager-dictated dispatch rank of the current op at its work
                # center -- gap-free position (1..N) in the live queue, identical
                # to the kiosk/board RUN chip; null when unranked/not queued.
                # Advisory context on this cross-machine list, never a sort key.
                "run_order": run_positions.get(current_op.id),
                "status": wo.status.value if hasattr(wo.status, "value") else wo.status,
                "operation_status": (
                    current_op.status.value if hasattr(current_op.status, "value") else current_op.status
                ),
                "scheduled_start": current_op.scheduled_start.isoformat() if current_op.scheduled_start else None,
                "scheduled_end": current_op.scheduled_end.isoformat() if current_op.scheduled_end else None,
                "due_date": wo.due_date.isoformat() if wo.due_date else None,
                "quantity": float(wo.quantity_ordered),
                "quantity_complete": float(wo.quantity_complete or 0),
                "priority": wo.priority,
                "total_operations": len(operations),
                "operations_complete": sum(1 for op in operations if is_operation_finished(op.status)),
                "remaining_hours": remaining_hours,
                "setup_hours": float(current_op.setup_time_hours or 0),
                "run_hours": float(current_op.run_time_hours or 0),
            }
        )

    return result


@router.get("/jobs")
def get_scheduled_jobs(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    work_center_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get all operations for scheduling view (legacy endpoint)"""
    query = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part))
        # Onclause pinned -- two FK paths to work_orders since migration 080.
        .join(WorkOrder, WorkOrderOperation.work_order_id == WorkOrder.id)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.status.in_([WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS, WorkOrderStatus.ON_HOLD]),
            WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
        )
    )

    if work_center_id:
        query = query.filter(WorkOrderOperation.work_center_id == work_center_id)

    operations = query.order_by(WorkOrder.priority, WorkOrder.due_date, WorkOrderOperation.sequence).all()

    result = []
    for op in operations:
        wo = op.work_order
        result.append(
            {
                "id": op.id,
                "work_order_id": wo.id,
                "work_order_number": wo.work_order_number,
                "operation_id": op.id,
                "operation_name": op.name,
                "operation_number": op.operation_number,
                "sequence": op.sequence,
                "part_number": wo.part.part_number if wo.part else "",
                "part_name": wo.part.name if wo.part else "",
                "work_center_id": op.work_center_id,
                "status": op.status.value if hasattr(op.status, "value") else op.status,
                "scheduled_start": op.scheduled_start.isoformat() if op.scheduled_start else None,
                "scheduled_end": op.scheduled_end.isoformat() if op.scheduled_end else None,
                "due_date": wo.due_date.isoformat() if wo.due_date else None,
                "quantity": wo.quantity_ordered,
                "priority": wo.priority,
                "setup_hours": op.setup_time_hours or 0,
                "run_hours": op.run_time_hours or 0,
            }
        )

    return result


class WorkOrderScheduleUpdate(BaseModel):
    scheduled_start: date
    work_center_id: Optional[int] = None  # Override first operation's work center
    forward_schedule: bool = False  # Cascade schedule through all subsequent operations


class EarliestScheduleRequest(BaseModel):
    work_center_id: Optional[int] = None
    start_date: Optional[date] = None
    horizon_days: int = 90
    forward_schedule: bool = False


class BulkScheduleEarliestRequest(BaseModel):
    work_order_ids: List[int]
    horizon_days: int = 90
    forward_schedule: bool = False


class CapacityForDateRequest(BaseModel):
    work_center_id: int
    target_date: date
    work_order_id: Optional[int] = None
    forward_schedule: bool = False


@router.put("/work-orders/{work_order_id}/schedule")
def schedule_work_order(
    work_order_id: int,
    schedule: WorkOrderScheduleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Schedule an entire work order by scheduling its first operation.
    The work order will automatically flow through subsequent operations as each completes.

    Writes an audit_log UPDATE row for the current operation (work center / run
    order / schedule / status old->new diff), same as the dedicated move
    endpoints (invariant 2). A genuine no-op self-suppresses.
    """
    # Lock order: the dispatch lock BEFORE the row locks load_locked_material_readiness takes.
    _lock_dispatch_order_if_move_requested(db, company_id, schedule.work_center_id)
    work_order = _load_work_order_for_scheduling(db, work_order_id, company_id)
    materials = load_locked_material_readiness(
        db, company_id, [work_order], datetime.now(ZoneInfo("America/Chicago")).date()
    )[work_order.id]
    operations, current_op = _get_current_operation(work_order)

    # Snapshot BEFORE any mutation: clear_run_order_on_move rewrites run_order and
    # _apply_work_order_schedule rewrites the schedule (and may flip status).
    old_values = _operation_audit_snapshot(current_op)

    target_work_center: Optional[WorkCenter] = None
    dispatch_before: Optional[dispatch_service.QueueSnapshot] = None
    dispatch_change_kind: Dict[int, DispatchChangeKind] = {}
    if schedule.work_center_id:
        target_work_center = _resolve_work_center(db, schedule.work_center_id, company_id)
        if schedule.work_center_id != current_op.work_center_id:
            # A real move (the dispatch lock is already held): take the notice "before"
            # snapshot of both machines BEFORE anything mutates.
            dispatch_before, dispatch_change_kind = _snapshot_move(
                db, company_id, current_op.work_center_id, schedule.work_center_id
            )
        # A reschedule that also moves the operation is still a move: the manual
        # dispatch rank belongs to the column it was dictated in, so it is dropped
        # here exactly as on the dedicated move endpoints. Without this the op
        # would arrive at the destination already outranking work the manager
        # actually ordered there.
        dispatch_service.clear_run_order_on_move(current_op, schedule.work_center_id)
        current_op.work_center_id = schedule.work_center_id

    schedule_result = _apply_work_order_schedule(
        work_order=work_order,
        operations=operations,
        current_op=current_op,
        scheduled_start=schedule.scheduled_start,
        forward_schedule=schedule.forward_schedule,
        calendars=load_working_calendars(db, company_id),
        materials=materials,
    )
    OperationalEventService(db).emit_best_effort(
        company_id=company_id,
        event_type="work_order_scheduled",
        source_module="scheduling",
        entity_type="work_order",
        entity_id=work_order.id,
        work_order_id=work_order.id,
        operation_id=current_op.id,
        user_id=current_user.id,
        severity="info",
        event_payload={
            "work_order_number": work_order.work_order_number,
            "scheduled_start": current_op.scheduled_start.isoformat(),
            "forward_schedule": schedule.forward_schedule,
        },
    )
    work_center_ids = schedule_result["work_center_ids"]
    # Audit the current operation only — it is the actor-visible object of this
    # endpoint. Downstream ops rewritten by _apply_work_order_schedule are not
    # individually audited (deliberate scope); their count rides in extra_data.
    if target_work_center is not None and old_values["work_center_id"] != current_op.work_center_id:
        audit_description = f"Scheduled operation and moved it to work center {target_work_center.code}"
    else:
        audit_description = "Rescheduled operation"
    db.flush()
    audit.log_update(
        resource_type="work_order_operation",
        resource_id=current_op.id,
        resource_identifier=current_op.operation_number,
        old_values=old_values,
        new_values=_operation_audit_snapshot(current_op),
        description=audit_description,
        extra_data={
            "via": "schedule",
            "work_order_id": work_order.id,
            "forward_schedule": schedule.forward_schedule,
            "downstream_operations_scheduled": len(schedule_result["scheduled_operations"]) - 1,
        },
    )
    dispatch_changed_wc_ids = _record_move(db, company_id, current_user, dispatch_before, dispatch_change_kind)
    db.commit()
    dispatch_service.broadcast_dispatch_changes(company_id, dispatch_changed_wc_ids)

    if work_center_ids:
        SchedulingService(db, company_id).update_availability_rates(work_center_ids=work_center_ids, horizon_days=90)
    _broadcast_schedule_updates(
        work_order_id=work_order.id,
        operation_id=current_op.id,
        operation_work_center_id=current_op.work_center_id,
        work_center_ids=work_center_ids,
        company_id=company_id,
    )

    return {
        "message": f"Work order {work_order.work_order_number} scheduled",
        "work_order_id": work_order_id,
        "first_operation_id": current_op.id,
        "scheduled_start": current_op.scheduled_start.isoformat()[:10],
        "scheduled_end": current_op.scheduled_end.isoformat() if current_op.scheduled_end else None,
        "work_center_id": current_op.work_center_id,
        "total_operations": len(operations),
        "days_needed": schedule_result["days_needed"],
        "scheduled_operations": schedule_result.get("scheduled_operations", []),
    }


@router.post("/work-orders/{work_order_id}/schedule-earliest")
def schedule_work_order_earliest(
    work_order_id: int,
    request: EarliestScheduleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Schedule a work order at the earliest available date with capacity.

    Writes an audit_log UPDATE row for the current operation (work center / run
    order / schedule / status old->new diff), same as the dedicated move
    endpoints (invariant 2). A genuine no-op self-suppresses.
    """
    # Lock order: the dispatch lock BEFORE the row locks load_locked_material_readiness takes.
    # Only a request naming a work center can move the operation (the target defaults to the
    # current work center below), so that is exactly when the lock is needed.
    _lock_dispatch_order_if_move_requested(db, company_id, request.work_center_id)
    work_order = _load_work_order_for_scheduling(db, work_order_id, company_id)
    materials = load_locked_material_readiness(
        db, company_id, [work_order], datetime.now(ZoneInfo("America/Chicago")).date()
    )[work_order.id]
    operations, current_op = _get_current_operation(work_order)

    target_work_center_id = request.work_center_id or current_op.work_center_id
    if not target_work_center_id:
        raise HTTPException(status_code=400, detail="Current operation has no work center")

    target_work_center = _resolve_work_center(db, target_work_center_id, company_id)

    # Snapshot BEFORE any mutation: clear_run_order_on_move rewrites run_order and
    # _apply_work_order_schedule rewrites the schedule (and may flip status).
    old_values = _operation_audit_snapshot(current_op)

    dispatch_before: Optional[dispatch_service.QueueSnapshot] = None
    dispatch_change_kind: Dict[int, DispatchChangeKind] = {}
    if target_work_center_id != current_op.work_center_id:
        # A real move (the dispatch lock is already held): snapshot both machines BEFORE
        # anything mutates.
        dispatch_before, dispatch_change_kind = _snapshot_move(
            db, company_id, current_op.work_center_id, target_work_center_id
        )

    # Same rule as the explicit reschedule above: if this call actually moves the
    # operation to another work center, its manual dispatch rank is dropped (a
    # no-op re-send of the current work center leaves the rank alone).
    dispatch_service.clear_run_order_on_move(current_op, target_work_center_id)
    current_op.work_center_id = target_work_center_id

    earliest_start = _find_earliest_capacity_date(
        db=db,
        company_id=company_id,
        operation=current_op,
        operations=operations,
        work_center_id=target_work_center_id,
        start_date=max(
            request.start_date or datetime.now(ZoneInfo("America/Chicago")).date(),
            material_start_date(materials) or date.min,
        ),
        horizon_days=request.horizon_days,
        forward_schedule=request.forward_schedule,
        parallel=work_order_runs_operations_in_parallel(work_order),
    )

    schedule_result = _apply_work_order_schedule(
        work_order=work_order,
        operations=operations,
        current_op=current_op,
        scheduled_start=earliest_start,
        forward_schedule=request.forward_schedule,
        calendars=load_working_calendars(db, company_id),
        materials=materials,
    )
    OperationalEventService(db).emit_best_effort(
        company_id=company_id,
        event_type="work_order_scheduled_earliest",
        source_module="scheduling",
        entity_type="work_order",
        entity_id=work_order.id,
        work_order_id=work_order.id,
        operation_id=current_op.id,
        user_id=current_user.id,
        severity="info",
        event_payload={
            "work_order_number": work_order.work_order_number,
            "scheduled_start": earliest_start.isoformat(),
            "work_center_id": current_op.work_center_id,
            "forward_schedule": request.forward_schedule,
        },
    )
    work_center_ids = schedule_result["work_center_ids"]
    # Audit the current operation only — it is the actor-visible object of this
    # endpoint. Downstream ops rewritten by _apply_work_order_schedule are not
    # individually audited (deliberate scope); their count rides in extra_data.
    if old_values["work_center_id"] != current_op.work_center_id:
        audit_description = (
            f"Scheduled operation at earliest capacity and moved it to work center {target_work_center.code}"
        )
    else:
        audit_description = "Rescheduled operation at earliest capacity"
    db.flush()
    audit.log_update(
        resource_type="work_order_operation",
        resource_id=current_op.id,
        resource_identifier=current_op.operation_number,
        old_values=old_values,
        new_values=_operation_audit_snapshot(current_op),
        description=audit_description,
        extra_data={
            "via": "schedule_earliest",
            "work_order_id": work_order.id,
            "forward_schedule": request.forward_schedule,
            "downstream_operations_scheduled": len(schedule_result["scheduled_operations"]) - 1,
        },
    )
    dispatch_changed_wc_ids = _record_move(db, company_id, current_user, dispatch_before, dispatch_change_kind)
    db.commit()
    dispatch_service.broadcast_dispatch_changes(company_id, dispatch_changed_wc_ids)

    if work_center_ids:
        SchedulingService(db, company_id).update_availability_rates(work_center_ids=work_center_ids, horizon_days=90)
    _broadcast_schedule_updates(
        work_order_id=work_order.id,
        operation_id=current_op.id,
        operation_work_center_id=current_op.work_center_id,
        work_center_ids=work_center_ids,
        company_id=company_id,
    )

    return {
        "message": f"Work order {work_order.work_order_number} scheduled at earliest capacity",
        "work_order_id": work_order_id,
        "first_operation_id": current_op.id,
        "scheduled_start": earliest_start.isoformat(),
        "scheduled_end": current_op.scheduled_end.isoformat() if current_op.scheduled_end else None,
        "work_center_id": current_op.work_center_id,
        "total_operations": len(operations),
        "days_needed": schedule_result["days_needed"],
        "scheduled_operations": schedule_result.get("scheduled_operations", []),
    }


@router.put("/operations/{operation_id}/schedule")
def schedule_operation(
    operation_id: int,
    schedule: ScheduleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Schedule or reschedule an individual operation"""
    operation = (
        db.query(WorkOrderOperation)
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    work_order = _load_work_order_for_scheduling(db, operation.work_order_id, company_id)
    materials = load_locked_material_readiness(
        db, company_id, [work_order], datetime.now(ZoneInfo("America/Chicago")).date()
    )[work_order.id]
    validate_material_start(materials, schedule.scheduled_start)

    calendars = load_working_calendars(db, company_id, [operation.work_center_id])
    if calendars.get(operation.work_center_id, {}).get("version", 0) > 0:
        start_day = (
            schedule.scheduled_start.date()
            if isinstance(schedule.scheduled_start, datetime)
            else schedule.scheduled_start
        )
        end_day = (
            schedule.scheduled_end.date() if isinstance(schedule.scheduled_end, datetime) else schedule.scheduled_end
        )
        if not start_day or not end_day or end_day < start_day:
            raise HTTPException(422, "Choose a valid start and end date")
        available = sum(
            working_hours(calendars, operation.work_center_id, start_day + timedelta(days=i))
            for i in range((end_day - start_day).days + 1)
        )
        if (
            working_hours(calendars, operation.work_center_id, start_day) == 0
            or working_hours(calendars, operation.work_center_id, end_day) == 0
            or available < _operation_total_hours(operation)
        ):
            raise HTTPException(
                409, "These dates do not fit the work center calendar. Review working days and shift hours."
            )
    operation.scheduled_start = schedule.scheduled_start
    operation.scheduled_end = schedule.scheduled_end
    db.commit()

    SchedulingService(db, company_id).update_availability_rates(
        work_center_ids=[operation.work_center_id], horizon_days=90
    )

    safe_broadcast(
        broadcast_work_order_update,
        operation.work_order_id,
        {
            "event": "operation_scheduled",
            "operation_id": operation.id,
            "work_center_id": operation.work_center_id,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_scheduled",
            "work_order_id": operation.work_order_id,
            "operation_id": operation.id,
            "work_center_id": operation.work_center_id,
        },
        company_id=company_id,
    )
    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_scheduled",
                "work_order_id": operation.work_order_id,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )

    return {"message": "Operation scheduled", "operation_id": operation_id}


@router.put("/operations/{operation_id}/work-center")
def update_operation_work_center(
    operation_id: int,
    update: WorkCenterUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Move an operation to a different work center.

    Same physical action as the ``work_center_id`` branch of the work-orders
    ``update_operation`` endpoint, so it enforces the SAME contract (they must
    not drift): tenant-scoped lookups, refusal while anyone holds an open time
    session (a partly run, idle IN_PROGRESS op may move), refusal on completed
    or skipped ops (``operation_work_center_move.operation_move_blocker``), ``operation_group`` kept in
    step with the new work center, and an audited old->new diff (invariant 2).
    """
    operation = (
        db.query(WorkOrderOperation)
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    # Verify target work center exists in THIS tenant and is active
    work_center = (
        db.query(WorkCenter)
        .filter(
            WorkCenter.id == update.work_center_id,
            WorkCenter.company_id == company_id,
            WorkCenter.is_active == True,  # noqa: E712
        )
        .first()
    )
    if not work_center:
        raise HTTPException(status_code=404, detail="Work center not found or inactive")

    is_move = update.work_center_id != operation.work_center_id
    if is_move:
        # A real move: the dispatch-order lock FIRST (before any read the notice snapshot
        # compares against), then the operation row, so a concurrent clock-in serializes with
        # the eligibility check below (operation_work_center_move.lock_operations_for_move).
        dispatch_service.acquire_dispatch_order_lock(db, company_id)
        operation_work_center_move.lock_operations_for_move(db, [operation.id], company_id)

    # The ONE move rule (operation_work_center_move): refused while anyone is clocked in,
    # on a completed or skipped step -- NOT merely because the step is IN_PROGRESS.
    move_blocker = operation_work_center_move.operation_move_blocker(db, operation, company_id)
    if move_blocker:
        raise HTTPException(status_code=409, detail=move_blocker)

    audit = AuditService(db, current_user, request)
    old_values = {
        "work_center_id": operation.work_center_id,
        "operation_group": operation.operation_group,
        "run_order": operation.run_order,
    }

    dispatch_before: Optional[dispatch_service.QueueSnapshot] = None
    dispatch_change_kind: Dict[int, DispatchChangeKind] = {}
    if is_move:
        # Locks taken above (dispatch order, then the operation row); snapshot both machines
        # BEFORE anything mutates.
        dispatch_before, dispatch_change_kind = _snapshot_move(
            db, company_id, operation.work_center_id, update.work_center_id
        )

    old_wc_id = operation.work_center_id
    # The manual dispatch rank is scoped to the work center it was ranked IN, so it
    # is meaningless at the destination: the shared helper clears it and the op lands
    # unranked at the tail of the new column. Called BEFORE the reassignment (it
    # compares against the current work center) and carried in the audit diff below.
    dispatch_service.clear_run_order_on_move(operation, update.work_center_id)
    operation.work_center_id = update.work_center_id
    operation.operation_group = get_work_center_group(work_center)

    db.flush()
    audit.log_update(
        resource_type="work_order_operation",
        resource_id=operation.id,
        resource_identifier=operation.operation_number,
        old_values=old_values,
        new_values={
            "work_center_id": operation.work_center_id,
            "operation_group": operation.operation_group,
            "run_order": operation.run_order,
        },
        description=f"Moved operation to work center {work_center.code}",
    )
    dispatch_changed_wc_ids = _record_move(db, company_id, current_user, dispatch_before, dispatch_change_kind)
    db.commit()
    dispatch_service.broadcast_dispatch_changes(company_id, dispatch_changed_wc_ids)

    SchedulingService(db, company_id).update_availability_rates(
        work_center_ids=list({old_wc_id, update.work_center_id}), horizon_days=90
    )

    safe_broadcast(
        broadcast_work_order_update,
        operation.work_order_id,
        {
            "event": "operation_moved",
            "operation_id": operation.id,
            "old_work_center_id": old_wc_id,
            "new_work_center_id": update.work_center_id,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_moved",
            "work_order_id": operation.work_order_id,
            "operation_id": operation.id,
            "old_work_center_id": old_wc_id,
            "new_work_center_id": update.work_center_id,
        },
        company_id=company_id,
    )
    if old_wc_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            old_wc_id,
            {
                "event": "operation_moved",
                "work_order_id": operation.work_order_id,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_shop_floor_update,
        update.work_center_id,
        {
            "event": "operation_moved",
            "work_order_id": operation.work_order_id,
            "operation_id": operation.id,
        },
        company_id=company_id,
    )

    return {
        "message": "Operation moved to new work center",
        "operation_id": operation_id,
        "old_work_center_id": old_wc_id,
        "new_work_center_id": update.work_center_id,
        "new_work_center_code": work_center.code,
    }


@router.get("/capacity")
def get_capacity_summary(
    start_date: str,
    end_date: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get capacity utilization by work center"""
    calendars = load_working_calendars(db, company_id)
    start = datetime.strptime(start_date, "%Y-%m-%d").date()
    end = datetime.strptime(end_date, "%Y-%m-%d").date()
    if end < start:
        raise HTTPException(status_code=400, detail="end_date must be on or after start_date")

    work_centers = (
        db.query(WorkCenter)
        .filter(
            WorkCenter.is_active == True,
            WorkCenter.company_id == company_id,
        )
        .order_by(WorkCenter.code)
        .all()
    )

    wc_ids = [wc.id for wc in work_centers]
    operations = []
    if wc_ids:
        operations = (
            db.query(WorkOrderOperation)
            # Onclause pinned -- two FK paths to work_orders since migration 080.
            .join(WorkOrder, WorkOrderOperation.work_order_id == WorkOrder.id)
            .filter(
                WorkOrder.company_id == company_id,
                WorkOrderOperation.work_center_id.in_(wc_ids),
                WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
                WorkOrderOperation.scheduled_start.isnot(None),
            )
            .all()
        )

    operations_by_wc: Dict[int, List[WorkOrderOperation]] = {wc.id: [] for wc in work_centers}
    for op in operations:
        op_start = op.scheduled_start.date() if isinstance(op.scheduled_start, datetime) else op.scheduled_start
        op_end = op_start
        if op.scheduled_end:
            op_end = op.scheduled_end.date() if isinstance(op.scheduled_end, datetime) else op.scheduled_end
        if op_end < op_start:
            op_end = op_start
        if op_end < start or op_start > end:
            continue
        if op.work_center_id in operations_by_wc:
            operations_by_wc[op.work_center_id].append(op)

    result = []
    for wc in work_centers:
        load_map = _build_daily_load_for_work_center(operations_by_wc.get(wc.id, []), calendars)
        total_hours = sum(hours for load_date, hours in load_map.items() if start <= load_date <= end)
        days = (end - start).days + 1
        daily_capacity = max(0.1, float(wc.capacity_hours_per_day or 8.0))
        available_hours = sum(working_hours(calendars, wc.id, start + timedelta(days=offset)) for offset in range(days))

        result.append(
            {
                "work_center_id": wc.id,
                "work_center_code": wc.code,
                "work_center_name": wc.name,
                "scheduled_hours": round(total_hours, 2),
                "available_hours": round(available_hours, 2),
                "capacity_hours_per_day": round(daily_capacity, 2),
                "utilization_pct": round((total_hours / available_hours * 100), 1) if available_hours > 0 else 0,
                "operation_count": len(operations_by_wc.get(wc.id, [])),
                "overloaded": total_hours > available_hours,
            }
        )

    return result


@router.get("/capacity-heatmap")
def get_capacity_heatmap(
    start_date: str,
    end_date: str,
    work_center_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get per-day capacity utilization by work center with overload flags."""
    calendars = load_working_calendars(db, company_id)
    start = datetime.strptime(start_date, "%Y-%m-%d").date()
    end = datetime.strptime(end_date, "%Y-%m-%d").date()
    if end < start:
        raise HTTPException(status_code=400, detail="end_date must be on or after start_date")

    query = db.query(WorkCenter).filter(WorkCenter.is_active == True, WorkCenter.company_id == company_id)
    if work_center_id:
        query = query.filter(WorkCenter.id == work_center_id)
    work_centers = query.order_by(WorkCenter.code).all()
    if work_center_id and not work_centers:
        raise HTTPException(status_code=404, detail="Work center not found")

    if not work_centers:
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "overload_cells": 0,
            "overloaded_work_centers": [],
            "work_centers": [],
        }

    wc_ids = [wc.id for wc in work_centers]
    operations = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_center_id.in_(wc_ids),
            WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
            WorkOrderOperation.scheduled_start.isnot(None),
        )
        .all()
    )

    daily_load_by_wc: Dict[int, Dict[date, Dict[str, float]]] = {}
    for wc in work_centers:
        daily_load_by_wc[wc.id] = {}
        cursor = start
        while cursor <= end:
            daily_load_by_wc[wc.id][cursor] = {"hours": 0.0, "jobs": 0.0}
            cursor += timedelta(days=1)

    for op in operations:
        if not op.work_center_id:
            continue
        op_start = op.scheduled_start.date() if isinstance(op.scheduled_start, datetime) else op.scheduled_start
        op_end = op_start
        if op.scheduled_end:
            op_end = op.scheduled_end.date() if isinstance(op.scheduled_end, datetime) else op.scheduled_end
        if op_end < op_start:
            op_end = op_start
        if op_end < start or op_start > end:
            continue

        for day, hours in _build_daily_load_for_work_center([op], calendars).items():
            if start <= day <= end and hours > 0:
                bucket = daily_load_by_wc[op.work_center_id][day]
                bucket["hours"] += hours
                bucket["jobs"] += 1.0

    overload_cells = 0
    overloaded_work_centers: Set[int] = set()
    result_rows: List[Dict[str, Any]] = []
    for wc in work_centers:
        daily_capacity = max(0.1, float(wc.capacity_hours_per_day or 8.0))
        day_rows: List[Dict[str, Any]] = []
        cursor = start
        while cursor <= end:
            daily_capacity = working_hours(calendars, wc.id, cursor)
            bucket = daily_load_by_wc[wc.id][cursor]
            scheduled_hours = float(bucket["hours"])
            utilization_pct = (scheduled_hours / daily_capacity * 100.0) if daily_capacity > 0 else 0.0
            overloaded = scheduled_hours > daily_capacity
            if overloaded:
                overload_cells += 1
                overloaded_work_centers.add(wc.id)
            day_rows.append(
                {
                    "date": cursor.isoformat(),
                    "scheduled_hours": round(scheduled_hours, 2),
                    "capacity_hours": round(daily_capacity, 2),
                    "utilization_pct": round(utilization_pct, 1),
                    "job_count": int(bucket["jobs"]),
                    "overloaded": overloaded,
                }
            )
            cursor += timedelta(days=1)
        result_rows.append(
            {
                "work_center_id": wc.id,
                "work_center_code": wc.code,
                "work_center_name": wc.name,
                "capacity_hours_per_day": round(daily_capacity, 2),
                "days": day_rows,
            }
        )

    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "overload_cells": overload_cells,
        "overloaded_work_centers": sorted(overloaded_work_centers),
        "work_centers": result_rows,
    }


@router.post("/auto-schedule")
def auto_schedule_operations(
    work_center_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """DEPRECATED: Use /run endpoint instead"""
    # Legacy endpoint - redirect to new constraint-based scheduling
    work_center_ids = [work_center_id] if work_center_id else None

    scheduling_service = SchedulingService(db, company_id)
    results = scheduling_service.run_scheduling(work_center_ids=work_center_ids, horizon_days=90, optimize_setup=False)

    return {
        "message": f"Scheduled {results['scheduled_count']} operations",
        "scheduled_count": results["scheduled_count"],
        "conflicts": results["conflict_count"],
    }


@router.post("/run")
def run_scheduling(
    request: SchedulingRunRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Run constraint-based scheduling algorithm"""

    scheduling_service = SchedulingService(db, company_id)
    results = scheduling_service.run_scheduling(
        work_center_ids=request.work_center_ids,
        horizon_days=request.horizon_days,
        optimize_setup=request.optimize_setup,
    )
    OperationalEventService(db).emit_best_effort(
        company_id=company_id,
        event_type="scheduling_run",
        source_module="scheduling",
        entity_type="scheduling_run",
        user_id=current_user.id,
        severity="info" if results.get("conflict_count", 0) == 0 else "medium",
        event_payload={
            "work_center_ids": request.work_center_ids,
            "horizon_days": request.horizon_days,
            "optimize_setup": request.optimize_setup,
            "scheduled_count": results.get("scheduled_count", 0),
            "conflict_count": results.get("conflict_count", 0),
        },
    )
    db.commit()

    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "scheduling_run",
            "work_center_ids": request.work_center_ids,
            "horizon_days": request.horizon_days,
        },
        company_id=company_id,
    )

    return results


@router.get("/conflicts", response_model=List[SchedulingConflict])
def get_scheduling_conflicts(
    work_center_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get current scheduling conflicts (over-capacity situations)"""

    scheduling_service = SchedulingService(db, company_id)

    # Initialize capacity for all work centers
    work_centers = db.query(WorkCenter).filter(WorkCenter.is_active == True, WorkCenter.company_id == company_id).all()
    scheduling_service._initialize_capacity(work_centers, 90)

    conflicts = scheduling_service.detect_conflicts(work_center_id)

    return conflicts


@router.post("/load-chart", response_model=List[LoadChartDataPoint])
def get_load_chart(
    request: LoadChartRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get work center load chart data"""

    scheduling_service = SchedulingService(db, company_id)

    # Initialize capacity (tenant-scoped)
    wc = (
        db.query(WorkCenter)
        .filter(WorkCenter.id == request.work_center_id, WorkCenter.company_id == company_id)
        .first()
    )
    if not wc:
        raise HTTPException(status_code=404, detail="Work center not found")

    days = (request.end_date - request.start_date).days
    scheduling_service._initialize_capacity([wc], max(days, 90))

    load_data = scheduling_service.get_load_chart(request.work_center_id, request.start_date, request.end_date)

    return load_data


@router.put("/work-orders/{work_order_id}/unschedule")
def unschedule_work_order(
    work_order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Clear the schedule for a work order (reset all non-complete operations)."""
    work_order = _load_work_order_for_scheduling(db, work_order_id, company_id)
    operations = sorted(work_order.operations, key=lambda op: op.sequence)

    cleared_count = 0
    work_center_ids: Set[int] = set()
    for op in operations:
        if is_operation_finished(op.status):
            continue
        if op.scheduled_start is not None:
            cleared_count += 1
            if op.work_center_id:
                work_center_ids.add(op.work_center_id)
        op.scheduled_start = None
        op.scheduled_end = None
        if op.status == OperationStatus.READY:
            op.status = OperationStatus.PENDING

    db.commit()

    if work_center_ids:
        SchedulingService(db, company_id).update_availability_rates(
            work_center_ids=list(work_center_ids), horizon_days=90
        )

    safe_broadcast(
        broadcast_work_order_update, work_order_id, {"event": "work_order_unscheduled"}, company_id=company_id
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {"event": "work_order_unscheduled", "work_order_id": work_order_id},
        company_id=company_id,
    )

    return {
        "message": f"Cleared schedule for {work_order.work_order_number}",
        "work_order_id": work_order_id,
        "operations_cleared": cleared_count,
    }


@router.post("/capacity-for-date")
def get_capacity_for_date(
    request: CapacityForDateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get capacity details for a specific work center on a specific date."""
    calendars = load_working_calendars(db, company_id)
    wc = _resolve_work_center(db, request.work_center_id, company_id)
    daily_capacity = working_hours(calendars, wc.id, request.target_date)

    scheduled_ops = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_center_id == request.work_center_id,
            WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
            WorkOrderOperation.scheduled_start.isnot(None),
        )
        .all()
    )
    if request.work_order_id:
        scheduled_ops = [op for op in scheduled_ops if op.work_order_id != request.work_order_id]

    daily_load = _build_daily_load_for_work_center(scheduled_ops, calendars)
    existing_hours = daily_load.get(request.target_date, 0.0)

    projected_hours = 0.0
    projected_total_hours = 0.0
    projected_jobs_on_date = []
    if request.work_order_id:
        work_order = _load_work_order_for_scheduling(db, request.work_order_id, company_id)
        if work_order.company_id != company_id:
            raise HTTPException(status_code=404, detail="Work order not found")
        operations, current_op = _get_current_operation(work_order)
        try:
            projected_ops = _project_work_order_schedule(
                operations=operations,
                current_op=current_op,
                scheduled_start=request.target_date,
                work_center_id=request.work_center_id,
                forward_schedule=request.forward_schedule,
                calendars=calendars,
                parallel=work_order_runs_operations_in_parallel(work_order),
            )
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        projected_total_hours = sum(float(projection["hours"] or 0) for projection in projected_ops)
        for projection in projected_ops:
            if projection["work_center_id"] != request.work_center_id:
                continue
            op_start = projection["scheduled_start"]
            op_end = projection["scheduled_end"]
            if op_start <= request.target_date <= op_end:
                hours_on_date = _projection_daily_load(projection, calendars).get(request.target_date, 0)
                projected_hours += hours_on_date
                op = projection["operation"]
                projected_jobs_on_date.append(
                    {
                        "work_order_id": op.work_order_id,
                        "work_order_number": work_order.work_order_number,
                        "operation_name": op.name,
                        "hours": hours_on_date,
                        "projected": True,
                    }
                )

    used_hours = existing_hours + projected_hours
    available_hours = max(0.0, daily_capacity - used_hours)
    utilization_pct = (used_hours / daily_capacity * 100.0) if daily_capacity > 0 else 0.0

    # Get the jobs scheduled on that date
    jobs_on_date = []
    for op in scheduled_ops:
        op_start = op.scheduled_start.date() if isinstance(op.scheduled_start, datetime) else op.scheduled_start
        op_end = op_start
        if op.scheduled_end:
            op_end = op.scheduled_end.date() if isinstance(op.scheduled_end, datetime) else op.scheduled_end
        if op_start <= request.target_date <= op_end:
            wo = op.work_order
            jobs_on_date.append(
                {
                    "work_order_id": op.work_order_id,
                    "work_order_number": wo.work_order_number if wo else "?",
                    "operation_name": op.name,
                    "hours": _build_daily_load_for_work_center([op], calendars).get(request.target_date, 0),
                    "projected": False,
                }
            )
    jobs_on_date.extend(projected_jobs_on_date)

    return {
        "work_center_id": request.work_center_id,
        "work_center_code": wc.code,
        "date": request.target_date.isoformat(),
        "capacity_hours": round(daily_capacity, 2),
        "existing_hours": round(existing_hours, 2),
        "projected_hours": round(projected_hours, 2),
        "projected_total_hours": round(projected_total_hours, 2),
        "used_hours": round(used_hours, 2),
        "available_hours": round(available_hours, 2),
        "utilization_pct": round(utilization_pct, 1),
        "overloaded": used_hours > daily_capacity,
        "jobs_on_date": jobs_on_date,
    }


@router.post("/bulk-schedule-earliest")
def bulk_schedule_earliest(
    request: BulkScheduleEarliestRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Schedule multiple work orders at their earliest available capacity in one call."""
    results = []
    errors = []
    scoped_orders = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.id.in_(request.work_order_ids),
            WorkOrder.is_deleted.is_(False),
        )
        .all()
    )
    by_id = {wo.id: wo for wo in scoped_orders}
    material_jobs = load_locked_material_readiness(
        db,
        company_id,
        [by_id[key] for key in request.work_order_ids if key in by_id],
        datetime.now(ZoneInfo("America/Chicago")).date(),
    )

    for wo_id in request.work_order_ids:
        try:
            work_order = _load_work_order_for_scheduling(db, wo_id, company_id)
            operations, current_op = _get_current_operation(work_order)

            target_wc_id = current_op.work_center_id
            if not target_wc_id:
                errors.append({"work_order_id": wo_id, "error": "No work center assigned"})
                continue

            materials = material_jobs[wo_id]
            earliest_start = _find_earliest_capacity_date(
                db=db,
                company_id=company_id,
                operation=current_op,
                operations=operations,
                work_center_id=target_wc_id,
                start_date=material_start_date(materials),
                horizon_days=request.horizon_days,
                forward_schedule=request.forward_schedule,
                parallel=work_order_runs_operations_in_parallel(work_order),
            )

            _apply_work_order_schedule(
                work_order=work_order,
                operations=operations,
                current_op=current_op,
                scheduled_start=earliest_start,
                forward_schedule=request.forward_schedule,
                calendars=load_working_calendars(db, company_id),
                materials=materials,
            )
            OperationalEventService(db).emit_best_effort(
                company_id=company_id,
                event_type="work_order_scheduled_earliest",
                source_module="scheduling",
                entity_type="work_order",
                entity_id=work_order.id,
                work_order_id=work_order.id,
                operation_id=current_op.id,
                user_id=current_user.id,
                severity="info",
                event_payload={
                    "work_order_number": work_order.work_order_number,
                    "scheduled_start": earliest_start.isoformat(),
                    "bulk": True,
                    "forward_schedule": request.forward_schedule,
                },
            )
            results.append(
                {
                    "work_order_id": wo_id,
                    "work_order_number": work_order.work_order_number,
                    "scheduled_start": earliest_start.isoformat(),
                    "scheduled_end": current_op.scheduled_end.isoformat() if current_op.scheduled_end else None,
                    "work_center_id": target_wc_id,
                }
            )
        except HTTPException as exc:
            errors.append({"work_order_id": wo_id, "error": exc.detail})
        except Exception as exc:
            errors.append({"work_order_id": wo_id, "error": str(exc)})

    db.commit()

    # Update availability rates for all affected work centers
    affected_wc_ids = list({r["work_center_id"] for r in results})
    if affected_wc_ids:
        SchedulingService(db, company_id).update_availability_rates(work_center_ids=affected_wc_ids, horizon_days=90)

    safe_broadcast(
        broadcast_dashboard_update,
        {"event": "bulk_schedule_complete", "scheduled_count": len(results)},
        company_id=company_id,
    )

    return {
        "scheduled_count": len(results),
        "error_count": len(errors),
        "results": results,
        "errors": errors,
    }


@router.post("/run-background")
async def run_scheduling_background(
    request: SchedulingRunRequest,
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Queue scheduling run as background job (scoped to the caller's tenant)"""

    await enqueue_job(
        "run_scheduling_job",
        work_center_ids=request.work_center_ids,
        horizon_days=request.horizon_days,
        optimize_setup=request.optimize_setup,
        company_id=company_id,
    )

    return {"message": "Scheduling job queued"}


@router.get("/work-centers/{work_center_id}/calendar")
def get_working_calendar(
    work_center_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    _resolve_work_center(db, work_center_id, company_id)
    return load_working_calendars(db, company_id, [work_center_id])[work_center_id]


@router.put("/work-centers/{work_center_id}/calendar")
def update_working_calendar(
    work_center_id: int,
    payload: WorkingCalendarUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    center = (
        db.query(WorkCenter)
        .filter(
            WorkCenter.company_id == company_id,
            WorkCenter.id == work_center_id,
            WorkCenter.is_active == True,
        )
        .with_for_update()
        .populate_existing()
        .first()
    )
    if center is None:
        raise HTTPException(404, "Work center not found")
    # One writer of working_calendars rows, shared with the production-calendar sync.
    saved = save_working_calendar(
        db,
        company_id,
        center,
        weekly_hours=payload.weekly_hours,
        overrides=[entry.model_dump(mode="json") for entry in payload.overrides],
        expected_version=payload.expected_version,
        user_id=current_user.id,
    )
    audit_working_calendar_save(audit, saved)
    after = saved.after
    db.commit()
    invalidate_work_centers_cache(center.id)
    safe_broadcast(
        broadcast_dashboard_update,
        {"event": "working_calendar_updated", "work_center_id": work_center_id},
        company_id=company_id,
    )
    return after
