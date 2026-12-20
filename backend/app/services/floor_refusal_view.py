"""Floor read payloads: the same refusal texts the write verbs already raise.

This module is a DISPLAY view over the existing gates. It never decides who may
start, clock in, or complete — those verbs still refuse on their own. The lists
it returns are ``clock_in_blockers`` / ``complete_blockers`` /
``work_order_start_blocker`` verbatim, plus the required-process-sheet-steps
text the floor complete verb already raises. ``gauge_blocked_reason`` is the
recording-time ``_validate_gauge`` sentence for a last live gauge that is no
longer current; Complete does not revalidate gauges on existing records.

A station principal has no operator identity, so its clock-in list omits the
already-clocked-in check (that gate needs a user) and its qualification
payload is the unobtrusive flag only — never the exception messages.
"""

from __future__ import annotations

from datetime import date
from typing import Iterable, Optional, Sequence

from sqlalchemy.orm import Session

from app.models.calibration import CalibrationStatus, Equipment
from app.models.operational_event import OperationalEvent
from app.models.process_sheet import OperationStepRecord, WOOperationStep
from app.models.time_entry import TimeEntry
from app.models.user import User, UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation
from app.services.operation_action_gates import (
    CLOCK_IN_ALLOWED_STATUSES,
    COMPLETE_ALLOWED_STATUSES,
    MSG_ALREADY_CLOCKED_IN,
    MSG_ALREADY_COMPLETE,
    MSG_NO_LABOR_RECORDED,
    MSG_NOT_READY_TO_START,
    MSG_ON_HOLD_CANNOT_COMPLETE,
    MSG_PREDECESSORS_INCOMPLETE,
    MSG_WRONG_WORK_CENTER,
    clock_in_blockers,
    complete_blockers,
    operation_blocked_by_predecessors,
    work_order_start_blocker,
)
from app.services.operator_qualification_service import OPERATOR_QUALIFICATION_EVENT_TYPE
from app.services.process_sheet_service import step_counts_for_operations
from app.services.work_order_state_service import (
    TERMINAL_WO_STATUSES,
    is_laser_dispatch_work_order,
    operation_blocked_by_incomplete_predecessors,
    work_order_runs_operations_in_parallel,
)

# Same sentence the floor complete verb 409s with (STEPS_INCOMPLETE.detail).
MSG_STEPS_INCOMPLETE = "Required process-sheet steps are missing conforming records for this operation"

# Roles that see the qualification-exception messages, not only the job chip.
QUALIFICATION_ALERT_ROLES = frozenset(
    {
        UserRole.ADMIN,
        UserRole.MANAGER,
        UserRole.SUPERVISOR,
        UserRole.QUALITY,
        UserRole.PLATFORM_ADMIN,
    }
)


def viewer_sees_qualification_details(user: Optional[User]) -> bool:
    """True when this identified reader is a supervisor-class role."""
    if user is None:
        return False
    if getattr(user, "is_superuser", False):
        return True
    role = user.role
    if isinstance(role, str):
        try:
            role = UserRole(role)
        except ValueError:
            return False
    return role in QUALIFICATION_ALERT_ROLES


def gauge_out_of_cal_detail(equipment: Equipment) -> str:
    """Byte-identical to ``process_sheet_service._validate_gauge``'s 409 detail."""
    return (
        f"Gauge '{equipment.name}' ({equipment.equipment_id}) is not calibration-current — "
        "use a current gauge or route this one to calibration"
    )


def _gauge_is_current(equipment: Equipment) -> bool:
    status = equipment.status.value if hasattr(equipment.status, "value") else equipment.status
    return (
        status == CalibrationStatus.ACTIVE.value
        and equipment.next_calibration_date is not None
        and equipment.next_calibration_date >= date.today()
    )


def station_clock_in_blockers(
    db: Session,
    operation: WorkOrderOperation,
    work_center_id: Optional[int] = None,
) -> list[str]:
    """``clock_in_blockers`` without the already-clocked-in check (no user on a station)."""
    reasons: list[str] = []
    if work_center_id is not None and operation.work_center_id != work_center_id:
        reasons.append(MSG_WRONG_WORK_CENTER)
    work_order_reason = work_order_start_blocker(operation.work_order)
    if work_order_reason:
        reasons.append(work_order_reason)
    if operation.status not in CLOCK_IN_ALLOWED_STATUSES:
        reasons.append(MSG_NOT_READY_TO_START)
    if operation_blocked_by_predecessors(db, operation):
        reasons.append(MSG_PREDECESSORS_INCOMPLETE)
    return reasons


def _status_value(status) -> str:
    return status.value if hasattr(status, "value") else str(status)


def _clock_in_list_from_facts(
    operation: WorkOrderOperation,
    *,
    already_clocked_in: bool,
    blocked_by_predecessors: bool,
    work_center_id: Optional[int],
    include_already_clocked_in: bool,
) -> list[str]:
    """Same order and texts as ``clock_in_blockers`` / ``station_clock_in_blockers``."""
    reasons: list[str] = []
    if include_already_clocked_in and already_clocked_in:
        reasons.append(MSG_ALREADY_CLOCKED_IN)
    if work_center_id is not None and operation.work_center_id != work_center_id:
        reasons.append(MSG_WRONG_WORK_CENTER)
    work_order_reason = work_order_start_blocker(operation.work_order)
    if work_order_reason:
        reasons.append(work_order_reason)
    if operation.status not in CLOCK_IN_ALLOWED_STATUSES:
        reasons.append(MSG_NOT_READY_TO_START)
    if blocked_by_predecessors:
        reasons.append(MSG_PREDECESSORS_INCOMPLETE)
    return reasons


def _complete_list_from_facts(
    operation: WorkOrderOperation,
    work_order: WorkOrder,
    *,
    blocked_by_predecessors: bool,
    has_labor_evidence: bool,
) -> list[str]:
    """Same order and texts as ``complete_blockers``."""
    reasons: list[str] = []
    if work_order.status in TERMINAL_WO_STATUSES:
        reasons.append(f"cannot complete operation: work order is {_status_value(work_order.status)}")
    if operation.status == OperationStatus.COMPLETE:
        reasons.append(MSG_ALREADY_COMPLETE)
    elif operation.status not in COMPLETE_ALLOWED_STATUSES:
        if operation.status == OperationStatus.ON_HOLD:
            reasons.append(MSG_ON_HOLD_CANNOT_COMPLETE)
        else:
            reasons.append(f"Cannot complete operation with status: {_status_value(operation.status)}")
    if operation.status == OperationStatus.READY and work_order.status not in TERMINAL_WO_STATUSES:
        start_reason = work_order_start_blocker(work_order)
        if start_reason:
            reasons.append(start_reason)
    if blocked_by_predecessors:
        reasons.append(MSG_PREDECESSORS_INCOMPLETE)
    if operation.id is not None and not has_labor_evidence:
        reasons.append(MSG_NO_LABOR_RECORDED)
    return reasons


def _gate_facts_for_operations(
    db: Session,
    operations: Sequence[WorkOrderOperation],
    *,
    company_id: int,
    user_id: Optional[int],
) -> tuple[set[int], set[int], set[int]]:
    """Open-entry, labor, and predecessor facts for a page of operations.

    Three queries total, independent of row count: the kiosk queue and held
    list poll every 10-15s and must stay flat. The predicates match
    ``get_open_time_entry``, ``operation_has_labor_evidence``, and
    ``operation_blocked_by_predecessors``.
    """
    ids = [op.id for op in operations if op.id is not None]
    if not ids:
        return set(), set(), set()

    open_ids: set[int] = set()
    if user_id is not None:
        open_ids = {
            row[0]
            for row in db.query(TimeEntry.operation_id)
            .filter(
                TimeEntry.user_id == user_id,
                TimeEntry.operation_id.in_(ids),
                TimeEntry.clock_out.is_(None),
            )
            .all()
        }

    labor_ids = {
        row[0]
        for row in db.query(TimeEntry.operation_id)
        .filter(TimeEntry.company_id == company_id, TimeEntry.operation_id.in_(ids))
        .distinct()
        .all()
    }

    wo_ids = {op.work_order_id for op in operations if op.work_order_id is not None}
    siblings_by_wo: dict[int, list[WorkOrderOperation]] = {wo_id: [] for wo_id in wo_ids}
    if wo_ids:
        siblings = (
            db.query(WorkOrderOperation)
            .filter(
                WorkOrderOperation.company_id == company_id,
                WorkOrderOperation.work_order_id.in_(list(wo_ids)),
            )
            .all()
        )
        for sibling in siblings:
            siblings_by_wo.setdefault(sibling.work_order_id, []).append(sibling)

    blocked_ids: set[int] = set()
    for op in operations:
        work_order = op.work_order
        if is_laser_dispatch_work_order(work_order):
            continue
        incomplete = siblings_by_wo.get(op.work_order_id, [])
        if operation_blocked_by_incomplete_predecessors(
            op,
            incomplete,
            parallel=work_order_runs_operations_in_parallel(work_order),
        ):
            blocked_ids.add(op.id)
    return open_ids, labor_ids, blocked_ids


def qualification_exceptions_by_operation(
    db: Session,
    company_id: int,
    operation_ids: Sequence[int],
) -> dict[int, list[dict]]:
    """Latest recorded qualification exceptions per operation, tenant-scoped.

    Reads the warn-and-record OperationalEvent the clock-in / start already
    wrote. Empty input costs no query. Newest event wins when an operation
    was started more than once.
    """
    ids = [int(op_id) for op_id in operation_ids if op_id is not None]
    if not ids:
        return {}
    rows = (
        db.query(OperationalEvent)
        .filter(
            OperationalEvent.company_id == company_id,
            OperationalEvent.event_type == OPERATOR_QUALIFICATION_EVENT_TYPE,
            OperationalEvent.operation_id.in_(ids),
        )
        .order_by(OperationalEvent.occurred_at.desc(), OperationalEvent.id.desc())
        .all()
    )
    by_op: dict[int, list[dict]] = {}
    seen: set[int] = set()
    for row in rows:
        op_id = row.operation_id
        if op_id is None or op_id in seen:
            continue
        seen.add(op_id)
        payload = row.event_payload or {}
        exceptions = payload.get("qualification_exceptions") or []
        cleaned: list[dict] = []
        for item in exceptions:
            if not isinstance(item, dict):
                continue
            cleaned.append(
                {
                    "code": item.get("code"),
                    "severity": item.get("severity"),
                    "message": item.get("message"),
                    "reference_type": item.get("reference_type"),
                    "reference_id": item.get("reference_id"),
                    "user_id": row.user_id,
                }
            )
        if cleaned:
            by_op[op_id] = cleaned
    return by_op


def gauge_blocked_reason_by_operation(
    db: Session,
    company_id: int,
    operation_ids: Sequence[int],
) -> dict[int, str]:
    """Recording-time gauge text when the last live gauge record is no longer current.

    Uses the same currency rule as ``_validate_gauge``. This is not a completion
    gate: ``missing_required_steps`` does not revalidate gauges on existing
    records. An operation with no gauge record yet is omitted — the write still
    refuses at record time.
    """
    ids = [int(op_id) for op_id in operation_ids if op_id is not None]
    if not ids:
        return {}
    gauge_steps = (
        db.query(WOOperationStep)
        .filter(
            WOOperationStep.company_id == company_id,
            WOOperationStep.work_order_operation_id.in_(ids),
            WOOperationStep.requires_gauge.is_(True),
        )
        .all()
    )
    if not gauge_steps:
        return {}
    step_ids = [step.id for step in gauge_steps]
    records = (
        db.query(OperationStepRecord)
        .filter(
            OperationStepRecord.company_id == company_id,
            OperationStepRecord.wo_operation_step_id.in_(step_ids),
            OperationStepRecord.superseded_by_id.is_(None),
            OperationStepRecord.equipment_id.isnot(None),
        )
        .order_by(OperationStepRecord.recorded_at.desc(), OperationStepRecord.id.desc())
        .all()
    )
    latest_equipment_by_op: dict[int, int] = {}
    for record in records:
        op_id = record.work_order_operation_id
        if op_id in latest_equipment_by_op:
            continue
        if record.equipment_id is not None:
            latest_equipment_by_op[op_id] = record.equipment_id
    if not latest_equipment_by_op:
        return {}
    equipment_rows = (
        db.query(Equipment)
        .filter(
            Equipment.company_id == company_id,
            Equipment.id.in_(list(latest_equipment_by_op.values())),
        )
        .all()
    )
    equipment_by_id = {row.id: row for row in equipment_rows}
    reasons: dict[int, str] = {}
    for op_id, equipment_id in latest_equipment_by_op.items():
        equipment = equipment_by_id.get(equipment_id)
        if equipment is None or _gauge_is_current(equipment):
            continue
        reasons[op_id] = gauge_out_of_cal_detail(equipment)
    return reasons


def floor_refusal_fields(
    db: Session,
    operation: WorkOrderOperation,
    work_order: Optional[WorkOrder],
    *,
    company_id: int,
    user_id: Optional[int],
    work_center_id: Optional[int] = None,
    qualification_exceptions: Optional[Sequence[dict]] = None,
    include_qualification_details: bool = False,
    gauge_blocked_reason: Optional[str] = None,
    steps_total: int = 0,
    steps_recorded: int = 0,
    clock_in: Optional[list[str]] = None,
    complete: Optional[list[str]] = None,
) -> dict:
    """Additive floor-row keys. Existing keys on the caller stay unchanged."""
    if clock_in is None:
        if user_id is not None:
            clock_in = clock_in_blockers(db, operation, user_id, work_center_id)
        else:
            clock_in = station_clock_in_blockers(db, operation, work_center_id)
    if complete is None:
        complete = []
        if work_order is not None:
            complete = complete_blockers(db, operation, work_order, company_id)
    steps_reason = None
    if steps_total > 0 and steps_recorded < steps_total:
        steps_reason = MSG_STEPS_INCOMPLETE
    exceptions = list(qualification_exceptions or [])
    payload = {
        "clock_in_blockers": clock_in,
        "complete_blockers": complete,
        "gauge_blocked_reason": gauge_blocked_reason,
        "steps_incomplete_reason": steps_reason,
        "has_qualification_exception": bool(exceptions),
    }
    if include_qualification_details:
        payload["qualification_exceptions"] = exceptions
    return payload


def floor_refusal_fields_for_operations(
    db: Session,
    operations: Sequence[WorkOrderOperation],
    *,
    company_id: int,
    user: Optional[User],
    work_center_id: Optional[int] = None,
    step_counts: Optional[dict] = None,
) -> dict[int, dict]:
    """Batched qualification, gauge, and gate reads. Query count stays flat."""
    ops = [op for op in operations if op is not None and op.id is not None]
    ids = [op.id for op in ops]
    include_details = viewer_sees_qualification_details(user)
    qual = qualification_exceptions_by_operation(db, company_id, ids)
    gauges = gauge_blocked_reason_by_operation(db, company_id, ids)
    counts = step_counts if step_counts is not None else step_counts_for_operations(db, company_id, ops)
    user_id = user.id if user is not None else None
    open_ids, labor_ids, blocked_ids = _gate_facts_for_operations(db, ops, company_id=company_id, user_id=user_id)
    result: dict[int, dict] = {}
    for op in ops:
        bucket = counts.get(op.id, {"steps_total": 0, "steps_recorded": 0})
        station_wc = work_center_id if work_center_id is not None else op.work_center_id
        clock_in = _clock_in_list_from_facts(
            op,
            already_clocked_in=op.id in open_ids,
            blocked_by_predecessors=op.id in blocked_ids,
            work_center_id=station_wc,
            include_already_clocked_in=user_id is not None,
        )
        complete: list[str] = []
        if op.work_order is not None:
            complete = _complete_list_from_facts(
                op,
                op.work_order,
                blocked_by_predecessors=op.id in blocked_ids,
                has_labor_evidence=op.id in labor_ids,
            )
        result[op.id] = floor_refusal_fields(
            db,
            op,
            op.work_order,
            company_id=company_id,
            user_id=user_id,
            work_center_id=station_wc,
            qualification_exceptions=qual.get(op.id, []),
            include_qualification_details=include_details,
            gauge_blocked_reason=gauges.get(op.id),
            steps_total=int(bucket.get("steps_total") or 0),
            steps_recorded=int(bucket.get("steps_recorded") or 0),
            clock_in=clock_in,
            complete=complete,
        )
    return result


def qualification_alerts_for_viewer(
    refusal_by_op: dict[int, dict],
    operations: Iterable[WorkOrderOperation],
    *,
    include_details: bool,
) -> list[dict]:
    """Supervisor banner rows. Empty for operators and station principals."""
    if not include_details:
        return []
    alerts: list[dict] = []
    for op in operations:
        fields = refusal_by_op.get(op.id) or {}
        exceptions = fields.get("qualification_exceptions") or []
        if not exceptions:
            continue
        work_order = op.work_order
        alerts.append(
            {
                "operation_id": op.id,
                "work_order_id": op.work_order_id,
                "work_order_number": work_order.work_order_number if work_order is not None else None,
                "operation_number": op.operation_number,
                "operation_name": op.name,
                "qualification_exceptions": exceptions,
            }
        )
    return alerts
