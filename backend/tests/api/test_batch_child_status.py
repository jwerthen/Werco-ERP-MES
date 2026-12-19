"""Live batch-member status on the office read and the floor job row.

Reads ``work_order_batch_members``. Counts come from
``work_order_operation_progress``. ``parent_work_order_id`` stays the laser
link, and ``work_order_start_blocker`` does not know about these jobs.
"""

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderStatus
from app.services.operation_action_gates import work_order_start_blocker
from app.services.work_order_batch_status import batch_status_for_work_orders
from tests.api.kiosk_test_helpers import make_user, queue_url, user_headers
from tests.api.test_batch_release_create import _create, _headers, _housing, _user
from tests.lean_phase1_helpers import COMPANY_B

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _release(client: TestClient, user, work_order_id: int):
    response = client.post(f"/api/v1/work-orders/{work_order_id}/release", headers=_headers(user))
    assert response.status_code == status.HTTP_200_OK, response.text
    return response.json()


def _batch(client, db_session, n: int = 2):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    created = _create(client, user, housing, n)
    assert created.status_code == 201, created.text
    body = created.json()
    children = {row["release_group"]: row for row in body["work_orders"] if row["role"] == "batch_child"}
    units = [row for row in body["work_orders"] if row["role"] == "unit"]
    return user, body, children, units


def _mark_complete(db_session: Session, work_order_id: int) -> None:
    work_order = db_session.query(WorkOrder).filter(WorkOrder.id == work_order_id).one()
    work_order.status = WorkOrderStatus.COMPLETE
    for operation in work_order.operations:
        operation.status = OperationStatus.COMPLETE
        operation.quantity_complete = operation.component_quantity or work_order.quantity_ordered
    db_session.commit()


def test_unit_read_lists_the_other_members_with_progress_counts(client: TestClient, db_session: Session):
    user, body, children, units = _batch(client, db_session, 2)
    _mark_complete(db_session, children["BRAKE"]["id"])

    response = client.get(f"/api/v1/work-orders/{units[0]['id']}", headers=_headers(user))
    assert response.status_code == 200, response.text
    batch = response.json()["batch"]
    assert batch["batch_id"] == body["batch_id"]
    assert batch["member_role"] == "unit"
    assert batch["release_group"] is None
    children_rows = [row for row in batch["members"] if row["member_role"] == "batch_child"]
    by_group = {row["release_group"]: row for row in children_rows}
    assert set(by_group) == {"BRAKE", "ROLL", "WELD-SUB"}
    assert by_group["BRAKE"]["status"] == "complete"
    assert by_group["BRAKE"]["operation_count"] == 1
    assert by_group["BRAKE"]["operations_complete"] == 1
    assert by_group["ROLL"]["status"] == "draft"
    assert by_group["ROLL"]["operations_complete"] == 0
    assert units[0]["id"] not in {row["work_order_id"] for row in batch["members"]}
    assert units[1]["id"] in {row["work_order_id"] for row in batch["members"]}


def test_child_read_lists_the_unit_jobs(client: TestClient, db_session: Session):
    user, body, children, units = _batch(client, db_session, 4)
    response = client.get(f"/api/v1/work-orders/{children['BRAKE']['id']}", headers=_headers(user))
    assert response.status_code == 200, response.text
    batch = response.json()["batch"]
    assert batch["member_role"] == "batch_child"
    assert batch["release_group"] == "BRAKE"
    unit_rows = [row for row in batch["members"] if row["member_role"] == "unit"]
    assert [row["unit_number"] for row in unit_rows] == ["U-1", "U-2", "U-3", "U-4"]
    assert {row["work_order_id"] for row in unit_rows} == {row["id"] for row in units}
    assert children["ROLL"]["id"] in {row["work_order_id"] for row in batch["members"]}
    assert children["BRAKE"]["id"] not in {row["work_order_id"] for row in batch["members"]}

    by_number = client.get(
        f"/api/v1/work-orders/by-number/{children['BRAKE']['work_order_number']}",
        headers=_headers(user),
    )
    assert by_number.status_code == 200, by_number.text
    assert by_number.json()["batch"]["members"] == batch["members"]
    assert body["batch_id"] == batch["batch_id"]


def test_a_work_order_outside_a_batch_has_no_block(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    created = client.post(
        "/api/v1/work-orders/?auto_routing=false",
        headers=_headers(user),
        json={"part_id": housing.id, "quantity_ordered": 1, "priority": 5},
    )
    assert created.status_code == 201, created.text
    response = client.get(f"/api/v1/work-orders/{created.json()['id']}", headers=_headers(user))
    assert response.status_code == 200, response.text
    assert response.json()["batch"] is None


def test_another_company_cannot_read_the_batch(client: TestClient, db_session: Session):
    user, _body, _children, units = _batch(client, db_session, 2)
    outsider = make_user(db_session, company_id=COMPANY_B, role=UserRole.ADMIN)
    response = client.get(f"/api/v1/work-orders/{units[0]['id']}", headers=user_headers(outsider))
    assert response.status_code == 404
    assert user.company_id != outsider.company_id


def test_a_soft_deleted_sibling_is_omitted(client: TestClient, db_session: Session):
    user, _body, children, units = _batch(client, db_session, 2)
    sibling = db_session.query(WorkOrder).filter(WorkOrder.id == units[1]["id"]).one()
    sibling.is_deleted = True
    db_session.commit()
    response = client.get(f"/api/v1/work-orders/{children['ROLL']['id']}", headers=_headers(user))
    assert response.status_code == 200, response.text
    ids = {row["work_order_id"] for row in response.json()["batch"]["members"]}
    assert units[0]["id"] in ids
    assert units[1]["id"] not in ids


def test_parent_link_and_start_gate_are_unchanged(client: TestClient, db_session: Session):
    user, _body, children, units = _batch(client, db_session, 2)
    released = _release(client, user, units[0]["id"])
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == units[0]["id"]).one()
    db_session.refresh(stored)
    assert stored.parent_work_order_id is None
    assert work_order_start_blocker(stored) is None
    assert released["status"] == "released"
    child = db_session.query(WorkOrder).filter(WorkOrder.id == children["BRAKE"]["id"]).one()
    assert child.parent_work_order_id is None
    assert child.status == WorkOrderStatus.DRAFT
    assert work_order_start_blocker(child) is not None


def test_kiosk_queue_operation_detail_and_active_job_carry_the_block(client: TestClient, db_session: Session):
    user, _body, children, units = _batch(client, db_session, 2)
    _release(client, user, units[0]["id"])
    _release(client, user, children["BRAKE"]["id"])
    unit = db_session.query(WorkOrder).filter(WorkOrder.id == units[0]["id"]).one()
    db_session.refresh(unit)
    first = min(unit.operations, key=lambda operation: (operation.sequence, operation.id))
    operator = make_user(db_session, role=UserRole.OPERATOR)
    headers = user_headers(operator)

    queue = client.get(queue_url(first.work_center_id), headers=headers)
    assert queue.status_code == 200, queue.text
    row = next(item for item in queue.json()["queue"] if item["work_order_id"] == unit.id)
    assert row["batch"]["member_role"] == "unit"
    assert {
        member["release_group"] for member in row["batch"]["members"] if member["member_role"] == "batch_child"
    } == {"BRAKE", "ROLL", "WELD-SUB"}
    assert row["start_blocked_reason"] is None

    brake = db_session.query(WorkOrder).filter(WorkOrder.id == children["BRAKE"]["id"]).one()
    db_session.refresh(brake)
    brake_op = brake.operations[0]
    brake_queue = client.get(queue_url(brake_op.work_center_id), headers=headers)
    assert brake_queue.status_code == 200, brake_queue.text
    brake_row = next(item for item in brake_queue.json()["queue"] if item["work_order_id"] == brake.id)
    assert brake_row["batch"]["member_role"] == "batch_child"
    assert {member["unit_number"] for member in brake_row["batch"]["members"] if member["member_role"] == "unit"} == {
        "U-1",
        "U-2",
    }

    detail = client.get(f"/api/v1/shop-floor/operations/{first.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["work_order"]["batch"]["batch_id"] == row["batch"]["batch_id"]

    clocked = client.post(
        "/api/v1/shop-floor/clock-in",
        headers=headers,
        json={
            "work_order_id": unit.id,
            "operation_id": first.id,
            "work_center_id": first.work_center_id,
        },
    )
    assert clocked.status_code == 200, clocked.text
    active = client.get("/api/v1/shop-floor/my-active-job", headers=headers)
    assert active.status_code == 200, active.text
    job = active.json()["active_job"]
    assert job["work_order_id"] == unit.id
    assert job["batch"]["member_role"] == "unit"
    assert {
        member["release_group"] for member in job["batch"]["members"] if member["member_role"] == "batch_child"
    } == {"BRAKE", "ROLL", "WELD-SUB"}

    held = client.put(
        f"/api/v1/shop-floor/operations/{first.id}/hold",
        headers=_headers(user),
        json={"source": "desktop"},
    )
    assert held.status_code == 200, held.text
    held_queue = client.get(queue_url(first.work_center_id), headers=headers)
    assert held_queue.status_code == 200, held_queue.text
    held_row = next(item for item in held_queue.json()["held"] if item["work_order_id"] == unit.id)
    assert held_row["batch"]["member_role"] == "unit"
    assert {
        member["release_group"] for member in held_row["batch"]["members"] if member["member_role"] == "batch_child"
    } == {"BRAKE", "ROLL", "WELD-SUB"}


def test_batched_lookup_skips_empty_ids_and_non_members(client: TestClient, db_session: Session):
    """An empty id list writes nothing, and a mixed list leaves a non-member null."""
    user, _body, _children, units = _batch(client, db_session, 2)
    housing, *_ = _housing(db_session)
    created = client.post(
        "/api/v1/work-orders/?auto_routing=false",
        headers=_headers(user),
        json={"part_id": housing.id, "quantity_ordered": 1, "priority": 5},
    )
    assert created.status_code == 201, created.text
    outsider_id = created.json()["id"]

    assert batch_status_for_work_orders(db_session, user.company_id, []) == {}
    assert batch_status_for_work_orders(db_session, user.company_id, [None]) == {}

    mixed = batch_status_for_work_orders(db_session, user.company_id, [units[0]["id"], outsider_id, None])
    assert mixed[outsider_id] is None
    assert mixed[units[0]["id"]]["member_role"] == "unit"
    assert units[0]["id"] not in {row["work_order_id"] for row in mixed[units[0]["id"]]["members"]}


def test_a_job_outside_a_batch_still_queues_with_a_null_block(client: TestClient, db_session: Session):
    from tests.api.kiosk_test_helpers import make_wo_with_operation, make_work_center

    operator = make_user(db_session)
    center = make_work_center(db_session)
    _work_order, operation = make_wo_with_operation(db_session, work_center=center)
    body = client.get(queue_url(center.id), headers=user_headers(operator)).json()
    row = next(item for item in body["queue"] if item["operation_id"] == operation.id)
    assert "batch" in row and row["batch"] is None
