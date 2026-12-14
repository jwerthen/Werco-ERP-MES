"""A machine move and a clock-in serialize on the operation row.

The move rule is "refused while anyone is clocked in". Clock-in row-locks the operation
(``operation_action_gates.lock_operation_for_start``) before it writes its time entry, and
clocking into an already-running operation bumps neither status nor ``version`` -- so a move
that read "nobody clocked in" without that lock could commit alongside a concurrent clock-in,
leaving someone clocked in on the old machine while the step sits on the new one.

Every move door therefore takes, in order: the dispatch-order lock, then
``operation_work_center_move.lock_operations_for_move`` (operation rows, ascending id), then
the eligibility check. The tests run on SQLite, where ``FOR UPDATE`` is a no-op, so the
statement itself is asserted by dialect-compiling it for Postgres, and the ordering by
recording the calls each door makes.
"""

from typing import List

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderOperation
from app.services import dispatch_service, operation_work_center_move
from tests.api.kiosk_test_helpers import make_user, make_work_center, user_headers
from tests.api.short_count_helpers import add_entry, make_routing, set_op

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture
def calls(monkeypatch) -> List[str]:
    recorded: List[str] = []
    real_dispatch = dispatch_service.acquire_dispatch_order_lock
    real_lock = operation_work_center_move.lock_operations_for_move
    real_blocker = operation_work_center_move.operation_move_blocker

    def dispatch_lock(*args, **kwargs):
        recorded.append("dispatch_lock")
        return real_dispatch(*args, **kwargs)

    def row_lock(db, operation_ids, company_id):
        ids = sorted(operation_ids)
        recorded.append(f"row_lock:{ids}")
        return real_lock(db, ids, company_id)

    def blocker(*args, **kwargs):
        recorded.append("blocker")
        return real_blocker(*args, **kwargs)

    monkeypatch.setattr(dispatch_service, "acquire_dispatch_order_lock", dispatch_lock)
    monkeypatch.setattr(operation_work_center_move, "lock_operations_for_move", row_lock)
    monkeypatch.setattr(operation_work_center_move, "operation_move_blocker", blocker)
    return recorded


@pytest.fixture
def setup(db_session: Session):
    supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
    origin = make_work_center(db_session, name="Laser A")
    target = make_work_center(db_session, name="Laser B")
    wo, ops = make_routing(db_session, work_centers=[origin, origin], sequential=False)
    # Partly run, everyone clocked out: the case this lock protects.
    set_op(db_session, ops[0], status=OperationStatus.IN_PROGRESS)
    add_entry(db_session, supervisor, ops[0], produced=1, open_entry=False)
    return supervisor, wo, ops, origin, target


def _assert_order(recorded: List[str], expected_ids: List[int]) -> None:
    lock_entry = f"row_lock:{expected_ids}"
    assert "dispatch_lock" in recorded and lock_entry in recorded and "blocker" in recorded, recorded
    assert recorded.index("dispatch_lock") < recorded.index(lock_entry) < recorded.index("blocker"), recorded


def test_lock_statement_is_for_update_in_id_order(db_session: Session):
    sql = str(
        operation_work_center_move.operations_move_lock_query(db_session, [7, 3], 1).statement.compile(
            dialect=postgresql.dialect()
        )
    )
    assert "FOR UPDATE" in sql
    assert "ORDER BY work_order_operations.id" in sql
    assert "work_order_operations.company_id" in sql


def test_single_step_put_locks_after_dispatch_lock_before_the_check(client, db_session, setup, calls):
    supervisor, _, ops, _, target = setup
    db_session.expire_all()
    version = db_session.get(WorkOrderOperation, ops[0].id).version
    resp = client.put(
        f"/api/v1/work-orders/operations/{ops[0].id}",
        json={"work_center_id": target.id, "version": version},
        headers=user_headers(supervisor),
    )
    assert resp.status_code == 200, resp.text
    _assert_order(calls, [ops[0].id])


def test_bulk_move_locks_every_step_ascending_before_the_check(client, db_session, setup, calls):
    supervisor, wo, ops, _, target = setup
    db_session.expire_all()
    body = {
        "work_center_id": target.id,
        "operations": [
            {"id": op.id, "version": db_session.get(WorkOrderOperation, op.id).version} for op in reversed(ops)
        ],
    }
    resp = client.post(
        f"/api/v1/work-orders/{wo.id}/operations/move-work-center", json=body, headers=user_headers(supervisor)
    )
    assert resp.status_code == 200, resp.text
    _assert_order(calls, sorted(op.id for op in ops))


def test_scheduling_move_locks_after_dispatch_lock_before_the_check(client, db_session, setup, calls):
    supervisor, _, ops, _, target = setup
    resp = client.put(
        f"/api/v1/scheduling/operations/{ops[0].id}/work-center",
        json={"work_center_id": target.id},
        headers=user_headers(supervisor),
    )
    assert resp.status_code == 200, resp.text
    _assert_order(calls, [ops[0].id])


def test_a_clock_in_committed_first_is_seen_and_refuses_the_move(client, db_session, setup):
    supervisor, _, ops, origin, target = setup
    add_entry(db_session, supervisor, ops[0], open_entry=True)
    resp = client.put(
        f"/api/v1/scheduling/operations/{ops[0].id}/work-center",
        json={"work_center_id": target.id},
        headers=user_headers(supervisor),
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == operation_work_center_move.MSG_CLOCK_OUT_BEFORE_MOVE
    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, ops[0].id).work_center_id == origin.id
