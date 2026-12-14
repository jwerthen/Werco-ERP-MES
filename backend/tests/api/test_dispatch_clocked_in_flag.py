"""The dispatch board's ``clocked_in`` flag -- the ONE machine-move rule, rendered.

Owner decision 2026-12-14: an operation may move to another machine whenever nobody is
clocked in to it, whatever its status -- a partly run (IN_PROGRESS) nest everyone clocked out
of must be movable. The server refuses a move only on an open time entry
(``operation_work_center_move.operation_move_blocker``); the board and the work-order lanes
carry ``clocked_in`` computed by the same query
(``dispatch_service.operation_ids_with_open_time_entries``) so the UI offers exactly the
moves the server accepts.
"""

from datetime import datetime, timedelta

from fastapi import status
from sqlalchemy.orm import Session

from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus
from app.services import dispatch_service
from tests.api.dispatch_plan_helpers import BOARD_URL, LANES_URL, lane_for, make_plan_wo
from tests.api.kiosk_test_helpers import COMPANY_A, make_user, make_work_center, user_headers

COMPANY_B = COMPANY_A + 1


def _entry(db: Session, user, op, *, open_entry: bool, company_id: int = COMPANY_A) -> TimeEntry:
    now = datetime.utcnow()
    entry = TimeEntry(
        user_id=user.id,
        work_order_id=op.work_order_id,
        operation_id=op.id,
        work_center_id=op.work_center_id,
        entry_type=TimeEntryType.RUN,
        clock_in=now - timedelta(hours=1),
        clock_out=None if open_entry else now - timedelta(minutes=5),
        company_id=company_id,
    )
    db.add(entry)
    db.commit()
    return entry


def _board_rows(client, headers, wc_id) -> dict:
    resp = client.get(BOARD_URL, headers=headers)
    assert resp.status_code == status.HTTP_200_OK, resp.text
    column = next(c for c in resp.json()["work_centers"] if c["id"] == wc_id)
    return {row["operation_id"]: row for row in column["queue"]}


class TestBoardFlag:
    def test_flag_follows_open_entries_not_status(self, client, db_session: Session):
        manager = make_user(db_session, role=UserRole.MANAGER)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        wc = make_work_center(db_session)
        _, (idle_running, clocked, ready_op) = make_plan_wo(
            db_session,
            [
                (wc, OperationStatus.IN_PROGRESS, 10),
                (wc, OperationStatus.IN_PROGRESS, 20),
                (wc, OperationStatus.READY, 30),
            ],
            sequential=False,
        )
        # Partly run, everyone clocked out: movable.
        _entry(db_session, operator, idle_running, open_entry=False)
        # Someone on it right now: pinned.
        _entry(db_session, operator, clocked, open_entry=True)

        rows = _board_rows(client, user_headers(manager), wc.id)
        assert rows[idle_running.id]["status"] == "in_progress"
        assert rows[idle_running.id]["clocked_in"] is False
        assert rows[clocked.id]["clocked_in"] is True
        assert rows[ready_op.id]["clocked_in"] is False

    def test_lanes_carry_the_same_flag(self, client, db_session: Session):
        manager = make_user(db_session, role=UserRole.MANAGER)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        wc = make_work_center(db_session)
        wo, (idle_running, clocked) = make_plan_wo(
            db_session,
            [(wc, OperationStatus.IN_PROGRESS, 10), (wc, OperationStatus.IN_PROGRESS, 20)],
            sequential=False,
            dispatch_rank=1,
        )
        _entry(db_session, operator, idle_running, open_entry=False)
        _entry(db_session, operator, clocked, open_entry=True)

        resp = client.get(LANES_URL, headers=user_headers(manager))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        ops = {op["operation_id"]: op for op in lane_for(resp.json(), wo.id)["operations"]}
        assert ops[idle_running.id]["clocked_in"] is False
        assert ops[clocked.id]["clocked_in"] is True


class TestHelper:
    def test_is_tenant_scoped(self, db_session: Session):
        operator = make_user(db_session, role=UserRole.OPERATOR)
        wc = make_work_center(db_session)
        _, (op,) = make_plan_wo(db_session, [(wc, OperationStatus.IN_PROGRESS, 10)])
        _entry(db_session, operator, op, open_entry=True)

        assert dispatch_service.operation_ids_with_open_time_entries(db_session, COMPANY_A) == {op.id}
        assert dispatch_service.operation_ids_with_open_time_entries(db_session, COMPANY_A, [op.id]) == {op.id}
        assert dispatch_service.operation_ids_with_open_time_entries(db_session, COMPANY_A, []) == set()
        assert dispatch_service.operation_ids_with_open_time_entries(db_session, COMPANY_B, [op.id]) == set()

    def test_closed_entries_do_not_count(self, db_session: Session):
        operator = make_user(db_session, role=UserRole.OPERATOR)
        wc = make_work_center(db_session)
        _, (op,) = make_plan_wo(db_session, [(wc, OperationStatus.IN_PROGRESS, 10)])
        _entry(db_session, operator, op, open_entry=False)
        assert dispatch_service.operation_ids_with_open_time_entries(db_session, COMPANY_A, [op.id]) == set()
