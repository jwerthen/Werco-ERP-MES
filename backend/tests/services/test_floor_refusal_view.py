"""Direct coverage for floor refusal display helpers.

These reads never decide who may start, clock in, or complete. The tests pin
the display branches the floor payloads already rely on: station clock-in
lists, recording-time gauge text, qualification payload cleaning, and the
fallback that recomputes gate lists when a caller does not pass them in.
"""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.calibration import CalibrationStatus, Equipment
from app.models.operational_event import OperationalEvent
from app.models.process_sheet import OperationStepRecord, ProcessSheet, WOOperationStep
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderOperation, WorkOrderStatus
from app.services.floor_refusal_view import (
    MSG_STEPS_INCOMPLETE,
    floor_refusal_fields,
    floor_refusal_fields_for_operations,
    gauge_blocked_reason_by_operation,
    gauge_out_of_cal_detail,
    qualification_alerts_for_viewer,
    qualification_exceptions_by_operation,
    station_clock_in_blockers,
    viewer_sees_qualification_details,
)
from app.services.operation_action_gates import (
    MSG_ALREADY_COMPLETE,
    MSG_NO_LABOR_RECORDED,
    MSG_NOT_READY_TO_START,
    MSG_PREDECESSORS_INCOMPLETE,
    MSG_WORK_ORDER_NOT_RELEASED,
    MSG_WRONG_WORK_CENTER,
    clock_in_blockers,
    complete_blockers,
)
from app.services.operator_qualification_service import OPERATOR_QUALIFICATION_EVENT_TYPE
from tests.api.kiosk_test_helpers import make_user, make_wo_with_operation, make_work_center

pytestmark = [pytest.mark.unit, pytest.mark.requires_db]

_seq = {"n": 40000}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _source_sheet(db, company_id: int = 1) -> ProcessSheet:
    sheet = ProcessSheet(
        sheet_number=f"PS-FRV-{_next():06d}",
        title="Floor refusal gauge sheet",
        revision="A",
        status="released",
        company_id=company_id,
    )
    db.add(sheet)
    db.commit()
    db.refresh(sheet)
    return sheet


def _gauge_step(db, operation: WorkOrderOperation) -> WOOperationStep:
    source = _source_sheet(db, company_id=operation.company_id)
    step = WOOperationStep(
        company_id=operation.company_id,
        work_order_operation_id=operation.id,
        source_sheet_id=source.id,
        source_sheet_revision=source.revision,
        sequence=_next(),
        label="Bore diameter",
        step_type="measurement",
        is_required=True,
        config={"lsl": 0.98, "nominal": 1.0, "usl": 1.02, "unit": "in", "decimals": 3},
        requires_gauge=True,
    )
    db.add(step)
    db.commit()
    db.refresh(step)
    return step


def _gauge(db, *, status=CalibrationStatus.ACTIVE, next_calibration_date=None, name="Caliper") -> Equipment:
    gauge = Equipment(
        equipment_id=f"GA-FRV-{_next():05d}",
        name=name,
        status=status,
        next_calibration_date=(
            next_calibration_date if next_calibration_date is not None else date.today() + timedelta(days=90)
        ),
        company_id=1,
    )
    db.add(gauge)
    db.commit()
    db.refresh(gauge)
    return gauge


def _record(db, operation, step, user, equipment, *, recorded_at=None, superseded_by_id=None):
    record = OperationStepRecord(
        company_id=operation.company_id,
        wo_operation_step_id=step.id,
        work_order_operation_id=operation.id,
        value_numeric=1.0,
        is_conforming=True,
        recorded_by=user.id,
        recorded_at=recorded_at or datetime.utcnow(),
        equipment_id=equipment.id if equipment is not None else None,
        superseded_by_id=superseded_by_id,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def test_viewer_sees_qualification_details_for_superuser_and_rejects_unknown_role():
    assert viewer_sees_qualification_details(None) is False
    assert viewer_sees_qualification_details(SimpleNamespace(is_superuser=True, role=UserRole.OPERATOR)) is True
    assert viewer_sees_qualification_details(SimpleNamespace(is_superuser=False, role="supervisor")) is True
    assert viewer_sees_qualification_details(SimpleNamespace(is_superuser=False, role="not-a-role")) is False
    assert viewer_sees_qualification_details(SimpleNamespace(is_superuser=False, role=UserRole.OPERATOR)) is False


def test_station_clock_in_blockers_cover_station_work_center_and_predecessor_gates(db_session):
    wc = make_work_center(db_session)
    other_wc = make_work_center(db_session)
    wo, first = make_wo_with_operation(
        db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED, sequential_operations=True
    )
    first.work_order = wo
    assert station_clock_in_blockers(db_session, first, wc.id) == []
    assert MSG_WRONG_WORK_CENTER in station_clock_in_blockers(db_session, first, other_wc.id)

    draft_wo, draft_op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.DRAFT)
    draft_op.work_order = draft_wo
    assert MSG_WORK_ORDER_NOT_RELEASED in station_clock_in_blockers(db_session, draft_op, wc.id)

    second = WorkOrderOperation(
        work_order_id=wo.id,
        work_center_id=wc.id,
        sequence=20,
        operation_number="OP20",
        name="Inspect",
        status=OperationStatus.ON_HOLD,
        company_id=wo.company_id,
    )
    db_session.add(second)
    db_session.commit()
    db_session.refresh(second)
    second.work_order = wo
    assert MSG_NOT_READY_TO_START in station_clock_in_blockers(db_session, second, wc.id)

    second.status = OperationStatus.READY
    db_session.commit()
    blocked = station_clock_in_blockers(db_session, second, wc.id)
    assert MSG_PREDECESSORS_INCOMPLETE in blocked


def test_batched_clock_in_list_names_a_wrong_work_center(db_session):
    wc = make_work_center(db_session)
    other_wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    wo, op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)
    op.work_order = wo

    fields = floor_refusal_fields_for_operations(
        db_session,
        [op],
        company_id=op.company_id,
        user=operator,
        work_center_id=other_wc.id,
        step_counts={op.id: {"steps_total": 0, "steps_recorded": 0}},
    )
    assert MSG_WRONG_WORK_CENTER in fields[op.id]["clock_in_blockers"]


def test_qualification_exceptions_skip_non_dict_items_and_keep_the_newest_event(db_session):
    wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    wo, op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)

    assert qualification_exceptions_by_operation(db_session, wo.company_id, []) == {}

    older = OperationalEvent(
        company_id=wo.company_id,
        event_type=OPERATOR_QUALIFICATION_EVENT_TYPE,
        source_module="shop_floor",
        operation_id=op.id,
        work_order_id=wo.id,
        user_id=operator.id,
        event_payload={"qualification_exceptions": [{"code": "old", "message": "older"}]},
        occurred_at=datetime.utcnow() - timedelta(hours=1),
    )
    newer = OperationalEvent(
        company_id=wo.company_id,
        event_type=OPERATOR_QUALIFICATION_EVENT_TYPE,
        source_module="shop_floor",
        operation_id=op.id,
        work_order_id=wo.id,
        user_id=operator.id,
        event_payload={
            "qualification_exceptions": [
                "skip-me",
                {
                    "code": "missing_skill",
                    "severity": "warning",
                    "message": "No weld cert",
                    "reference_type": "skill",
                    "reference_id": 9,
                },
            ]
        },
        occurred_at=datetime.utcnow(),
    )
    db_session.add_all([older, newer])
    db_session.commit()

    by_op = qualification_exceptions_by_operation(db_session, wo.company_id, [op.id, None])
    assert list(by_op) == [op.id]
    assert by_op[op.id] == [
        {
            "code": "missing_skill",
            "severity": "warning",
            "message": "No weld cert",
            "reference_type": "skill",
            "reference_id": 9,
            "user_id": operator.id,
        }
    ]


def test_gauge_blocked_reason_uses_the_last_live_out_of_cal_record(db_session):
    wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    wo, op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)

    assert gauge_blocked_reason_by_operation(db_session, wo.company_id, []) == {}
    assert gauge_blocked_reason_by_operation(db_session, wo.company_id, [op.id]) == {}

    step = _gauge_step(db_session, op)
    assert gauge_blocked_reason_by_operation(db_session, wo.company_id, [op.id]) == {}

    current = _gauge(db_session, name="Current caliper")
    stale = _gauge(
        db_session,
        status=CalibrationStatus.OVERDUE,
        next_calibration_date=date.today() - timedelta(days=1),
        name="Stale micrometer",
    )
    _record(
        db_session,
        op,
        step,
        operator,
        current,
        recorded_at=datetime.utcnow() - timedelta(hours=2),
    )
    _record(db_session, op, step, operator, stale, recorded_at=datetime.utcnow())

    reasons = gauge_blocked_reason_by_operation(db_session, wo.company_id, [op.id])
    assert reasons[op.id] == gauge_out_of_cal_detail(stale)

    current_only_wo, current_only_op = make_wo_with_operation(
        db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED
    )
    current_step = _gauge_step(db_session, current_only_op)
    _record(db_session, current_only_op, current_step, operator, current)
    assert gauge_blocked_reason_by_operation(db_session, current_only_wo.company_id, [current_only_op.id]) == {}


def test_floor_refusal_fields_recomputes_gate_lists_when_the_caller_omits_them(db_session):
    wc = make_work_center(db_session)
    other_wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    wo, op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.DRAFT)
    op.work_order = wo

    user_fields = floor_refusal_fields(
        db_session,
        op,
        wo,
        company_id=wo.company_id,
        user_id=operator.id,
        work_center_id=other_wc.id,
        steps_total=2,
        steps_recorded=1,
        qualification_exceptions=[{"code": "missing_skill", "message": "No weld cert"}],
        include_qualification_details=True,
    )
    assert user_fields["clock_in_blockers"] == clock_in_blockers(db_session, op, operator.id, other_wc.id)
    assert user_fields["complete_blockers"] == complete_blockers(db_session, op, wo, wo.company_id)
    assert user_fields["steps_incomplete_reason"] == MSG_STEPS_INCOMPLETE
    assert user_fields["has_qualification_exception"] is True
    assert user_fields["qualification_exceptions"][0]["code"] == "missing_skill"
    assert MSG_NO_LABOR_RECORDED in user_fields["complete_blockers"]

    station_fields = floor_refusal_fields(
        db_session,
        op,
        None,
        company_id=wo.company_id,
        user_id=None,
        work_center_id=wc.id,
    )
    assert station_fields["clock_in_blockers"] == station_clock_in_blockers(db_session, op, wc.id)
    assert station_fields["complete_blockers"] == []
    assert "qualification_exceptions" not in station_fields


def test_batched_complete_lists_cover_terminal_complete_and_pending_rows(db_session):
    wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)

    cancelled_wo, cancelled_op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.CANCELLED)
    cancelled_op.work_order = cancelled_wo

    complete_wo, complete_op = make_wo_with_operation(
        db_session,
        work_center=wc,
        wo_status=WorkOrderStatus.RELEASED,
        op_status=OperationStatus.COMPLETE,
    )
    complete_op.work_order = complete_wo

    pending_wo, pending_op = make_wo_with_operation(
        db_session,
        work_center=wc,
        wo_status=WorkOrderStatus.RELEASED,
        op_status=OperationStatus.PENDING,
    )
    pending_op.work_order = pending_wo

    held_wo, held_op = make_wo_with_operation(
        db_session,
        work_center=wc,
        wo_status=WorkOrderStatus.RELEASED,
        op_status=OperationStatus.ON_HOLD,
    )
    held_op.work_order = held_wo

    assert floor_refusal_fields_for_operations(db_session, [], company_id=cancelled_wo.company_id, user=operator) == {}

    fields = floor_refusal_fields_for_operations(
        db_session,
        [cancelled_op, complete_op, pending_op, held_op],
        company_id=cancelled_wo.company_id,
        user=operator,
        step_counts={
            cancelled_op.id: {"steps_total": 0, "steps_recorded": 0},
            complete_op.id: {"steps_total": 0, "steps_recorded": 0},
            pending_op.id: {"steps_total": 0, "steps_recorded": 0},
            held_op.id: {"steps_total": 0, "steps_recorded": 0},
        },
    )
    assert any(
        "cannot complete operation: work order is" in reason for reason in fields[cancelled_op.id]["complete_blockers"]
    )
    assert MSG_ALREADY_COMPLETE in fields[complete_op.id]["complete_blockers"]
    assert any(
        "Cannot complete operation with status:" in reason for reason in fields[pending_op.id]["complete_blockers"]
    )
    assert "Operation is on hold and cannot be completed" in fields[held_op.id]["complete_blockers"]


def test_laser_dispatch_rows_skip_predecessor_blocking(db_session):
    wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    wo, first = make_wo_with_operation(
        db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED, sequential_operations=True
    )
    wo.work_order_type = "laser_cutting"
    second = WorkOrderOperation(
        work_order_id=wo.id,
        work_center_id=wc.id,
        sequence=20,
        operation_number="OP20",
        name="Nest 2",
        status=OperationStatus.READY,
        company_id=wo.company_id,
    )
    db_session.add(second)
    db_session.commit()
    db_session.refresh(second)
    first.work_order = wo
    second.work_order = wo

    fields = floor_refusal_fields_for_operations(
        db_session,
        [first, second],
        company_id=wo.company_id,
        user=operator,
        step_counts={
            first.id: {"steps_total": 0, "steps_recorded": 0},
            second.id: {"steps_total": 0, "steps_recorded": 0},
        },
    )
    assert MSG_PREDECESSORS_INCOMPLETE not in fields[second.id]["clock_in_blockers"]
    assert MSG_PREDECESSORS_INCOMPLETE not in fields[second.id]["complete_blockers"]


def test_qualification_alerts_skip_rows_without_exceptions(db_session):
    wc = make_work_center(db_session)
    wo, flagged = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)
    _, clean = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)
    flagged.work_order = wo

    alerts = qualification_alerts_for_viewer(
        {
            flagged.id: {"qualification_exceptions": [{"code": "missing_skill", "message": "No weld cert"}]},
            clean.id: {"qualification_exceptions": []},
        },
        [flagged, clean],
        include_details=True,
    )
    assert [alert["operation_id"] for alert in alerts] == [flagged.id]
    assert qualification_alerts_for_viewer({}, [flagged], include_details=False) == []
