"""``POST /work-orders/{id}/operations/move-work-center`` -- move several steps to one machine.

The bulk twin of the single-step ``work_center_id`` move on ``PUT /work-orders/operations/{id}``.
Pins: the happy path (every listed step moved, run order cleared, one audit row each, reason
carried), all-or-nothing refusals (blocked step, stale version, foreign step, inactive or foreign
work center) with the rows read back unchanged, an already-there step reported unchanged, role
and tenant gates, and that the single-step PUT still answers with the shared rule's words.
"""

import pytest
from sqlalchemy.orm import Session

from app.models.user import UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrderOperation
from app.services.operation_action_gates import MSG_OPERATION_SKIPPED
from app.services.operation_work_center_move import MSG_CLOCK_OUT_BEFORE_MOVE, MSG_COMPLETED_CANNOT_MOVE
from tests.api.kiosk_test_helpers import make_user, make_work_center, user_headers
from tests.api.short_count_helpers import add_entry, fresh, make_routing, op_audit_rows, set_op

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_B = 2
READY, PENDING, IN_PROGRESS, COMPLETE, SKIPPED = (
    OperationStatus.READY,
    OperationStatus.PENDING,
    OperationStatus.IN_PROGRESS,
    OperationStatus.COMPLETE,
    OperationStatus.SKIPPED,
)


def move_url(wo) -> str:
    return f"/api/v1/work-orders/{wo.id}/operations/move-work-center"


def _body(db: Session, ops, work_center, reason=None) -> dict:
    db.expire_all()
    body = {
        "work_center_id": work_center.id,
        "operations": [{"id": op.id, "version": db.get(WorkOrderOperation, op.id).version} for op in ops],
    }
    if reason is not None:
        body["reason"] = reason
    return body


def _placement(db: Session, ops) -> list:
    db.expire_all()
    return [(db.get(WorkOrderOperation, op.id).work_center_id, db.get(WorkOrderOperation, op.id).version) for op in ops]


@pytest.fixture
def supervisor(db_session: Session):
    return make_user(db_session, role=UserRole.SUPERVISOR)


@pytest.fixture
def weld_unit(db_session: Session):
    """A released, sequenced 3-step routing at Fit-Up #1; Fit-Up #2 is the destination."""
    fit_up_1 = make_work_center(db_session, name="Fit-Up Station #1")
    fit_up_2 = make_work_center(db_session, name="Fit-Up Station #2")
    wo, ops = make_routing(db_session, work_centers=[fit_up_1, fit_up_1, fit_up_1], sequential=True)
    return wo, ops, fit_up_1, fit_up_2


class TestMovesEveryListedStep:
    def test_moves_all_steps_clears_run_order_and_audits_each(self, client, db_session, supervisor, weld_unit):
        wo, ops, fit_up_1, fit_up_2 = weld_unit
        set_op(db_session, ops[0], run_order=3)
        resp = client.post(
            move_url(wo),
            headers=user_headers(supervisor),
            json=_body(db_session, ops, fit_up_2, reason="Fit-Up #1 is down for repair"),
        )
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["moved_operation_ids"] == [op.id for op in ops]
        assert payload["unchanged_operation_ids"] == []
        assert {row["work_center_id"] for row in payload["operations"]} == {fit_up_2.id}

        for op in ops:
            row = fresh(db_session, WorkOrderOperation, op.id)
            assert row.work_center_id == fit_up_2.id
            assert row.run_order is None
            audits = op_audit_rows(db_session, op.id)
            assert len(audits) == 1
            extra = audits[0].extra_data
            assert extra["transition"] == "operations_moved_work_center"
            assert extra["reason"] == "Fit-Up #1 is down for repair"
            assert extra["batch_size"] == 3
            assert audits[0].old_values["work_center_id"] == fit_up_1.id
            assert audits[0].new_values["work_center_id"] == fit_up_2.id

    def test_reason_is_optional(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 200, resp.text
        assert op_audit_rows(db_session, ops[0].id)[0].extra_data["reason"] is None

    def test_a_step_already_there_is_reported_unchanged(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        set_op(db_session, ops[2], work_center_id=fit_up_2.id)
        version_before = fresh(db_session, WorkOrderOperation, ops[2].id).version
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 200, resp.text
        assert resp.json()["moved_operation_ids"] == [ops[0].id, ops[1].id]
        assert resp.json()["unchanged_operation_ids"] == [ops[2].id]
        assert fresh(db_session, WorkOrderOperation, ops[2].id).version == version_before
        assert op_audit_rows(db_session, ops[2].id) == []


class TestAllOrNothing:
    @pytest.mark.parametrize(
        "status, open_entry, expected",
        [
            (COMPLETE, False, MSG_COMPLETED_CANNOT_MOVE),
            (IN_PROGRESS, True, MSG_CLOCK_OUT_BEFORE_MOVE),
            (READY, True, MSG_CLOCK_OUT_BEFORE_MOVE),
            (SKIPPED, False, MSG_OPERATION_SKIPPED),
        ],
    )
    def test_one_blocked_step_moves_nothing(
        self, client, db_session, supervisor, weld_unit, status, open_entry, expected
    ):
        wo, ops, fit_up_1, fit_up_2 = weld_unit
        set_op(db_session, ops[0], status=status)
        if open_entry:
            add_entry(db_session, supervisor, ops[0], open_entry=True)
        before = _placement(db_session, ops)
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail.startswith("Nothing was moved.")
        assert expected in detail
        assert _placement(db_session, ops) == before
        assert all(wc == fit_up_1.id for wc, _ in before)
        assert all(op_audit_rows(db_session, op.id) == [] for op in ops)

    def test_partly_run_step_nobody_clocked_in_moves(self, client, db_session, supervisor, weld_unit):
        """Owner decision 2026-12-14: IN_PROGRESS alone is not a refusal -- only an open entry."""
        wo, ops, fit_up_1, fit_up_2 = weld_unit
        set_op(db_session, ops[0], status=IN_PROGRESS)
        entry = add_entry(db_session, supervisor, ops[0], produced=1, open_entry=False)
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 200, resp.text
        assert fresh(db_session, WorkOrderOperation, ops[0].id).work_center_id == fit_up_2.id
        # The run already made stays on the machine it ran on.
        assert fresh(db_session, type(entry), entry.id).work_center_id == fit_up_1.id

    def test_stale_version_moves_nothing(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        body = _body(db_session, ops, fit_up_2)
        body["operations"][1]["version"] += 1
        before = _placement(db_session, ops)
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=body)
        assert resp.status_code == 409
        assert _placement(db_session, ops) == before

    def test_a_step_of_another_work_order_is_404(self, client, db_session, supervisor, weld_unit):
        wo, ops, fit_up_1, fit_up_2 = weld_unit
        _, other_ops = make_routing(db_session, work_centers=[fit_up_1])
        before = _placement(db_session, [*ops, *other_ops])
        resp = client.post(
            move_url(wo), headers=user_headers(supervisor), json=_body(db_session, [*ops, *other_ops], fit_up_2)
        )
        assert resp.status_code == 404
        assert _placement(db_session, [*ops, *other_ops]) == before

    def test_inactive_work_center_is_404(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        wc = db_session.get(WorkCenter, fit_up_2.id)
        wc.is_active = False
        db_session.commit()
        before = _placement(db_session, ops)
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 404
        assert _placement(db_session, ops) == before

    def test_duplicate_listing_is_422(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        body = _body(db_session, [ops[0], ops[0]], fit_up_2)
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=body)
        assert resp.status_code == 422


class TestGates:
    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER])
    def test_floor_roles_are_refused(self, client, db_session, weld_unit, role):
        wo, ops, _, fit_up_2 = weld_unit
        user = make_user(db_session, role=role)
        before = _placement(db_session, ops)
        resp = client.post(move_url(wo), headers=user_headers(user), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 403
        assert _placement(db_session, ops) == before

    def test_another_companys_work_order_is_404(self, client, db_session, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        outsider = make_user(db_session, role=UserRole.ADMIN, company_id=COMPANY_B)
        before = _placement(db_session, ops)
        resp = client.post(move_url(wo), headers=user_headers(outsider), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 404
        assert _placement(db_session, ops) == before

    def test_another_companys_work_center_is_404(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, _ = weld_unit
        foreign_wc = make_work_center(db_session, company_id=COMPANY_B)
        before = _placement(db_session, ops)
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, foreign_wc))
        assert resp.status_code == 404
        assert _placement(db_session, ops) == before

    def test_a_deleted_work_order_is_404(self, client, db_session, supervisor, weld_unit):
        wo, ops, _, fit_up_2 = weld_unit
        wo.soft_delete(supervisor.id)
        db_session.commit()
        resp = client.post(move_url(wo), headers=user_headers(supervisor), json=_body(db_session, ops, fit_up_2))
        assert resp.status_code == 404


class TestSingleStepPutSharesTheRule:
    def test_put_still_refuses_a_completed_step(self, client, db_session, supervisor, weld_unit):
        _, ops, fit_up_1, fit_up_2 = weld_unit
        set_op(db_session, ops[0], status=COMPLETE)
        resp = client.put(
            f"/api/v1/work-orders/operations/{ops[0].id}",
            headers=user_headers(supervisor),
            json={"version": fresh(db_session, WorkOrderOperation, ops[0].id).version, "work_center_id": fit_up_2.id},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == MSG_COMPLETED_CANNOT_MOVE
        assert fresh(db_session, WorkOrderOperation, ops[0].id).work_center_id == fit_up_1.id

    def test_put_still_moves_one_step(self, client, db_session, supervisor, weld_unit):
        _, ops, _, fit_up_2 = weld_unit
        resp = client.put(
            f"/api/v1/work-orders/operations/{ops[1].id}",
            headers=user_headers(supervisor),
            json={"version": fresh(db_session, WorkOrderOperation, ops[1].id).version, "work_center_id": fit_up_2.id},
        )
        assert resp.status_code == 200, resp.text
        assert fresh(db_session, WorkOrderOperation, ops[1].id).work_center_id == fit_up_2.id
