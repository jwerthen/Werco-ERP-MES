"""Floor read payloads carry the existing start/complete gate texts for inline display.

These reads never decide who may start, clock in, or complete. They only copy
``clock_in_blockers`` / ``complete_blockers`` / ``work_order_start_blocker`` onto
the rows the operator screens already poll, plus a qualification flag (and, for
supervisor-class readers, the recorded exception messages).
"""

import pytest

from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderOperation, WorkOrderStatus
from app.services.operation_action_gates import (
    MSG_NO_LABOR_RECORDED,
    MSG_WORK_ORDER_NOT_RELEASED,
    MSG_WORK_ORDER_ON_HOLD,
    MSG_WRONG_WORK_CENTER,
    clock_in_blockers,
    complete_blockers,
)
from tests.api.kiosk_test_helpers import (
    bearer,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    make_wo_with_operation,
    make_work_center,
    queue_url,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture
def floor(db_session):
    wc = make_work_center(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
    return wc, operator, supervisor


def test_operations_list_carries_clock_in_and_complete_blockers(client, db_session, floor):
    wc, operator, _ = floor
    _, draft_op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.DRAFT)
    _, ready_op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)

    resp = client.get(
        "/api/v1/shop-floor/operations",
        params={"work_center_id": wc.id},
        headers=user_headers(operator),
    )
    assert resp.status_code == 200, resp.text
    rows = {row["id"]: row for row in resp.json()["operations"]}

    assert MSG_WORK_ORDER_NOT_RELEASED in rows[draft_op.id]["clock_in_blockers"]
    assert rows[draft_op.id]["start_blocked_reason"] == MSG_WORK_ORDER_NOT_RELEASED
    assert MSG_NO_LABOR_RECORDED in rows[ready_op.id]["complete_blockers"]
    assert rows[ready_op.id]["clock_in_blockers"] == []
    assert resp.json()["qualification_alerts"] == []


def test_kiosk_queue_rows_carry_gate_lists_for_user_and_station(client, db_session, floor):
    wc, operator, _ = floor
    _, held_wo_op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.ON_HOLD)

    user_resp = client.get(queue_url(wc.id), headers=user_headers(operator))
    assert user_resp.status_code == 200, user_resp.text
    user_row = next(row for row in user_resp.json()["queue"] if row["operation_id"] == held_wo_op.id)
    assert MSG_WORK_ORDER_ON_HOLD in user_row["clock_in_blockers"]
    assert user_row["has_qualification_exception"] is False
    assert "qualification_exceptions" not in user_row

    station = make_kiosk_station(db_session, work_center=wc)
    station_resp = client.get(queue_url(wc.id), headers=bearer(kiosk_token_for(station)))
    assert station_resp.status_code == 200, station_resp.text
    station_row = next(row for row in station_resp.json()["queue"] if row["operation_id"] == held_wo_op.id)
    assert MSG_WORK_ORDER_ON_HOLD in station_row["clock_in_blockers"]
    assert "qualification_exceptions" not in station_row
    assert station_resp.json()["qualification_alerts"] == []


def test_supervisor_sees_qualification_alerts_after_unqualified_clock_in(client, db_session, floor):
    wc, operator, supervisor = floor
    wo, op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)

    clock = client.post(
        "/api/v1/shop-floor/clock-in",
        json={
            "work_order_id": wo.id,
            "operation_id": op.id,
            "work_center_id": wc.id,
            "entry_type": "run",
        },
        headers=user_headers(operator),
    )
    assert clock.status_code == 200, clock.text
    assert clock.json()["qualification_exceptions"]

    operator_list = client.get(
        "/api/v1/shop-floor/operations",
        params={"work_center_id": wc.id},
        headers=user_headers(operator),
    )
    assert operator_list.status_code == 200, operator_list.text
    operator_row = next(row for row in operator_list.json()["operations"] if row["id"] == op.id)
    assert operator_row["has_qualification_exception"] is True
    assert "qualification_exceptions" not in operator_row
    assert operator_list.json()["qualification_alerts"] == []

    supervisor_list = client.get(
        "/api/v1/shop-floor/operations",
        params={"work_center_id": wc.id},
        headers=user_headers(supervisor),
    )
    assert supervisor_list.status_code == 200, supervisor_list.text
    supervisor_row = next(row for row in supervisor_list.json()["operations"] if row["id"] == op.id)
    assert supervisor_row["has_qualification_exception"] is True
    assert supervisor_row["qualification_exceptions"]
    alerts = supervisor_list.json()["qualification_alerts"]
    assert any(alert["operation_id"] == op.id for alert in alerts)


def test_operations_list_blocker_lists_match_the_write_gates(client, db_session, floor):
    """Display lists stay byte-identical to the write-verb gate functions."""
    wc, operator, _ = floor
    wo, op = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.DRAFT)

    resp = client.get(
        "/api/v1/shop-floor/operations",
        params={"work_center_id": wc.id},
        headers=user_headers(operator),
    )
    assert resp.status_code == 200, resp.text
    row = next(item for item in resp.json()["operations"] if item["id"] == op.id)

    db_session.refresh(op)
    db_session.refresh(wo)
    op.work_order = wo
    assert row["clock_in_blockers"] == clock_in_blockers(db_session, op, operator.id, wc.id)
    assert row["complete_blockers"] == complete_blockers(db_session, op, wo, operator.company_id)


def test_operation_details_judges_each_sibling_against_its_own_station(client, db_session, floor):
    """A sibling on another work center must not inherit the focused station."""
    wc, operator, _ = floor
    other_wc = make_work_center(db_session)
    wo, focused = make_wo_with_operation(db_session, work_center=wc, wo_status=WorkOrderStatus.RELEASED)
    sibling = WorkOrderOperation(
        work_order_id=wo.id,
        work_center_id=other_wc.id,
        sequence=20,
        operation_number="OP20",
        name="Machine features",
        status=OperationStatus.READY,
        company_id=wo.company_id,
    )
    db_session.add(sibling)
    db_session.commit()
    db_session.refresh(sibling)

    resp = client.get(
        f"/api/v1/shop-floor/operations/{focused.id}",
        headers=user_headers(operator),
    )
    assert resp.status_code == 200, resp.text
    rows = {row["id"]: row for row in resp.json()["all_operations"]}
    assert MSG_WRONG_WORK_CENTER not in rows[focused.id]["clock_in_blockers"]
    assert MSG_WRONG_WORK_CENTER not in rows[sibling.id]["clock_in_blockers"]

    db_session.refresh(sibling)
    sibling.work_order = wo
    assert rows[sibling.id]["clock_in_blockers"] == clock_in_blockers(db_session, sibling, operator.id, other_wc.id)
