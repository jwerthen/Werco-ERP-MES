"""Floor read payloads: the same refusal texts the write verbs already raise.

This module is a DISPLAY view over the existing gates. It never decides who may
start, clock in, or complete — those verbs still refuse on their own. The lists
it returns are ``clock_in_blockers`` / ``complete_blockers`` /
``work_order_start_blocker`` verbatim, plus two completion-adjacent texts the
floor complete verb already raises (required process-sheet steps, and an
out-of-cal gauge on a recorded measurement).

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
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.operation_action_gates import (
    CLOCK_IN_ALLOWED_STATUSES,
    MSG_NOT_READY_TO_START,
    MSG_PREDECESSORS_INCOMPLETE,
    MSG_WRONG_WORK_CENTER,
    clock_in_blockers,
    complete_blockers,
    operation_blocked_by_predecessors,
    work_order_start_blocker,
)
from app.services.operator_qualification_service import OPERATOR_QUALIFICATION_EVENT_TYPE
from app.services.process_sheet_service import step_counts_for_operations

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
    """Out-of-cal gauge text for operations whose last live gauge record is stale.

    Uses the same currency rule as ``_validate_gauge``. An operation with no
    gauge record yet is omitted — the write still refuses at record time.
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
) -> dict:
    """Additive floor-row keys. Existing keys on the caller stay unchanged."""
    if user_id is not None:
        clock_in = clock_in_blockers(db, operation, user_id, work_center_id)
    else:
        clock_in = station_clock_in_blockers(db, operation, work_center_id)
    complete: list[str] = []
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
    """Batched qualification + gauge reads, then per-row gate lists."""
    ops = [op for op in operations if op is not None and op.id is not None]
    ids = [op.id for op in ops]
    include_details = viewer_sees_qualification_details(user)
    qual = qualification_exceptions_by_operation(db, company_id, ids)
    gauges = gauge_blocked_reason_by_operation(db, company_id, ids)
    counts = step_counts if step_counts is not None else step_counts_for_operations(db, company_id, ops)
    user_id = user.id if user is not None else None
    result: dict[int, dict] = {}
    for op in ops:
        bucket = counts.get(op.id, {"steps_total": 0, "steps_recorded": 0})
        result[op.id] = floor_refusal_fields(
            db,
            op,
            op.work_order,
            company_id=company_id,
            user_id=user_id,
            work_center_id=work_center_id if work_center_id is not None else op.work_center_id,
            qualification_exceptions=qual.get(op.id, []),
            include_qualification_details=include_details,
            gauge_blocked_reason=gauges.get(op.id),
            steps_total=int(bucket.get("steps_total") or 0),
            steps_recorded=int(bucket.get("steps_recorded") or 0),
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
