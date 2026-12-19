"""Batch release can attach existing draft unit work orders instead of minting them."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus, WorkOrderType
from app.models.work_order_batch import WorkOrderBatch, WorkOrderBatchMember
from app.schemas.batch_release import BatchReleasePreviewRequest
from app.services.batch_release_attach import load_attachable_units
from app.services.batch_release_preview import preview_batch_release
from tests.api.kiosk_test_helpers import user_headers
from tests.api.test_batch_release_create import _headers, _housing, _user
from tests.lean_phase1_helpers import COMPANY_B, make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _draft_unit(
    client: TestClient,
    user: User,
    housing: Part,
    unit_number: str,
    *,
    quantity: float = 1,
    customer_po: str = "A040499",
    customer_name: str = "Miratech",
) -> dict:
    response = client.post(
        "/api/v1/work-orders/?auto_routing=false",
        headers=_headers(user),
        json={
            "part_id": housing.id,
            "quantity_ordered": quantity,
            "unit_number": unit_number,
            "priority": 5,
            "customer_po": customer_po,
            "customer_name": customer_name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _eligible(client: TestClient, user: User, housing: Part, search: str | None = None):
    params = {"part_id": housing.id}
    if search:
        params["search"] = search
    return client.get("/api/v1/work-orders/batch-release/eligible-units", headers=_headers(user), params=params)


def _attach_body(housing: Part, ids: list[int], **extra) -> dict:
    body = {
        "part_id": housing.id,
        "batch_quantity": len(ids),
        "unit_work_order_ids": ids,
        "customer_po": "A040499",
        "customer_name": "Miratech",
    }
    body.update(extra)
    return body


def test_eligible_units_lists_draft_qty_one_jobs_and_hides_the_rest(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    other = _housing(db_session)[0]
    keep = _draft_unit(client, user, housing, "1")
    _draft_unit(client, user, housing, "qty", quantity=4)
    released = _draft_unit(client, user, housing, "rel")
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == released["id"]).one()
    stored.status = WorkOrderStatus.RELEASED
    db_session.commit()
    _draft_unit(client, user, other, "other")

    listed = _eligible(client, user, housing)
    assert listed.status_code == 200, listed.text
    rows = listed.json()["work_orders"]
    assert [row["id"] for row in rows] == [keep["id"]]
    assert rows[0]["work_order_number"] == keep["work_order_number"]
    assert rows[0]["unit_number"] == "1"
    assert rows[0]["customer_po"] == "A040499"
    assert rows[0]["quantity_ordered"] == 1

    searched = _eligible(client, user, housing, search="A040499")
    assert searched.status_code == 200
    assert [row["id"] for row in searched.json()["work_orders"]] == [keep["id"]]
    missed = _eligible(client, user, housing, search="no-such-po")
    assert missed.json()["work_orders"] == []


def test_eligible_units_hides_jobs_already_in_a_batch_and_batch_pool_children(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    first = _draft_unit(client, user, housing, "1")
    second = _draft_unit(client, user, housing, "2")
    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [first["id"]]),
    )
    assert created.status_code == 201, created.text
    child_id = next(row["id"] for row in created.json()["work_orders"] if row["role"] == "batch_child")
    child = db_session.query(WorkOrder).filter(WorkOrder.id == child_id).one()
    child.part_id = housing.id
    child.quantity_ordered = 1
    child.work_order_type = WorkOrderType.BATCH_POOL.value
    db_session.commit()

    listed = _eligible(client, user, housing)
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()["work_orders"]] == [second["id"]]


def test_preview_attach_sizes_children_to_selected_units_and_writes_nothing(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    units = [_draft_unit(client, user, housing, str(index)) for index in range(1, 4)]
    before_orders = db_session.query(WorkOrder).count()
    before_audit = db_session.query(AuditLog).count()

    response = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [row["id"] for row in units]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_quantity"] == 3
    children = [row for row in body["work_orders"] if row["role"] == "batch_child"]
    attached = [row for row in body["work_orders"] if row["role"] == "unit"]
    assert [row["release_group"] for row in children] == ["BRAKE", "ROLL", "WELD-SUB"]
    assert children[0]["quantity_ordered"] == 3
    assert children[0]["operations"][0]["component_quantity"] == 6
    assert children[0]["operations"][0]["part_number"] == brake.part_number
    assert [row["work_order_id"] for row in attached] == [row["id"] for row in units]
    assert [row["unit_number"] for row in attached] == ["1", "2", "3"]
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before_orders
    assert db_session.query(AuditLog).count() == before_audit


def test_create_attach_mints_only_grouped_children_and_links_existing_units(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    units = [_draft_unit(client, user, housing, str(index)) for index in range(1, 3)]
    unit_ids = [row["id"] for row in units]
    before_ids = {row.id for row in db_session.query(WorkOrder.id).all()}

    response = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, unit_ids),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    children = [row for row in body["work_orders"] if row["role"] == "batch_child"]
    attached = [row for row in body["work_orders"] if row["role"] == "unit"]
    assert len(children) == 3
    assert [row["id"] for row in attached] == unit_ids
    assert all(row["work_order_type"] == "batch_pool" for row in children)
    assert all(row["quantity_ordered"] == 2 for row in children)

    db_session.expire_all()
    after = db_session.query(WorkOrder).all()
    new_rows = [row for row in after if row.id not in before_ids]
    assert len(new_rows) == 3
    assert all(row.work_order_type == WorkOrderType.BATCH_POOL.value for row in new_rows)
    assert all(row.parent_work_order_id is None for row in new_rows)
    stored_units = db_session.query(WorkOrder).filter(WorkOrder.id.in_(unit_ids)).all()
    assert all(row.parent_work_order_id is None for row in stored_units)
    assert all(row.status == WorkOrderStatus.DRAFT for row in stored_units)

    batch = db_session.query(WorkOrderBatch).filter(WorkOrderBatch.id == body["batch_id"]).one()
    assert batch.batch_quantity == 2
    members = db_session.query(WorkOrderBatchMember).filter(WorkOrderBatchMember.batch_id == batch.id).all()
    assert len(members) == 5
    assert {row.work_order_id for row in members if row.member_role == "unit"} == set(unit_ids)

    detail = client.get(f"/api/v1/work-orders/{unit_ids[0]}", headers=_headers(user))
    assert detail.status_code == 200, detail.text
    batch_block = detail.json()["batch"]
    assert batch_block["member_role"] == "unit"
    assert {row["release_group"] for row in batch_block["members"] if row["member_role"] == "batch_child"} == {
        "BRAKE",
        "ROLL",
        "WELD-SUB",
    }


def test_attach_refuses_ineligible_units(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    other = _housing(db_session)[0]
    good = _draft_unit(client, user, housing, "1")
    wrong_part = _draft_unit(client, user, other, "x")
    qty = _draft_unit(client, user, housing, "q", quantity=3)
    released = _draft_unit(client, user, housing, "r")
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == released["id"]).one()
    stored.status = WorkOrderStatus.RELEASED
    db_session.commit()

    for bad_id, fragment in (
        (wrong_part["id"], "not a work order for this assembly"),
        (qty["id"], "quantity 1"),
        (released["id"], "draft unit work orders only"),
    ):
        response = client.post(
            "/api/v1/work-orders/batch-release/preview",
            headers=_headers(user),
            json=_attach_body(housing, [good["id"], bad_id]),
        )
        assert response.status_code == 409, response.text
        assert fragment in response.json()["detail"]

    missing = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [good["id"], 999999]),
    )
    assert missing.status_code == 404


def test_second_attach_cannot_claim_the_same_unit(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")
    first = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert first.status_code == 201, first.text
    second = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert second.status_code == 409, second.text
    assert "already in a batch" in second.json()["detail"]


def test_attach_request_shape_is_validated(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")
    mismatch = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json={
            "part_id": housing.id,
            "batch_quantity": 2,
            "unit_work_order_ids": [unit["id"]],
        },
    )
    assert mismatch.status_code == 422
    both = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json={
            "part_id": housing.id,
            "batch_quantity": 1,
            "unit_numbers": ["1"],
            "unit_work_order_ids": [unit["id"]],
        },
    )
    assert both.status_code == 422
    explicit_null = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json={
            "part_id": housing.id,
            "batch_quantity": 1,
            "unit_numbers": ["1"],
            "unit_work_order_ids": None,
        },
    )
    assert explicit_null.status_code == 200, explicit_null.text


def test_operator_cannot_list_or_attach(client: TestClient, db_session: Session):
    admin = _user(db_session)
    operator = _user(db_session, role=UserRole.OPERATOR)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, admin, housing, "1")
    listed = _eligible(client, operator, housing)
    assert listed.status_code == 403
    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(operator),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert preview.status_code == 403


def test_another_company_cannot_attach_this_unit(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")
    outsider = make_user(db_session, company_id=COMPANY_B, role=UserRole.ADMIN)
    response = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=user_headers(outsider),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert response.status_code == 404


def test_create_new_units_path_still_mints_unit_jobs(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    response = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json={
            "part_id": housing.id,
            "batch_quantity": 2,
            "unit_numbers": ["U-1", "U-2"],
        },
    )
    assert response.status_code == 201, response.text
    units = [row for row in response.json()["work_orders"] if row["role"] == "unit"]
    assert len(units) == 2
    assert all(row["work_order_type"] == "production" for row in units)


def test_eligible_units_404_when_part_is_missing(client: TestClient, db_session: Session):
    user = _user(db_session)
    response = client.get(
        "/api/v1/work-orders/batch-release/eligible-units",
        headers=_headers(user),
        params={"part_id": 999999},
    )
    assert response.status_code == 404


def test_attach_refuses_batch_pool_and_non_production_units(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    pool = _draft_unit(client, user, housing, "pool")
    other = _draft_unit(client, user, housing, "laser")
    stored_pool = db_session.query(WorkOrder).filter(WorkOrder.id == pool["id"]).one()
    stored_pool.work_order_type = WorkOrderType.BATCH_POOL.value
    stored_other = db_session.query(WorkOrder).filter(WorkOrder.id == other["id"]).one()
    stored_other.work_order_type = WorkOrderType.LASER_CUTTING.value
    db_session.commit()

    pool_preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [pool["id"]]),
    )
    assert pool_preview.status_code == 409, pool_preview.text
    assert "batch-pool child" in pool_preview.json()["detail"]

    laser_preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [other["id"]]),
    )
    assert laser_preview.status_code == 409, laser_preview.text
    assert "not a production unit work order" in laser_preview.json()["detail"]


def test_attach_request_rejects_bad_ids_and_empty_selection(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")

    for payload in (
        {"part_id": housing.id, "batch_quantity": 1, "unit_work_order_ids": [0]},
        {"part_id": housing.id, "batch_quantity": 2, "unit_work_order_ids": [unit["id"], unit["id"]]},
        {"part_id": housing.id, "batch_quantity": 1, "unit_work_order_ids": []},
            {"part_id": housing.id, "batch_quantity": 20, "unit_work_order_ids": list(range(1, 22))},
    ):
        response = client.post(
            "/api/v1/work-orders/batch-release/preview",
            headers=_headers(user),
            json=payload,
        )
        assert response.status_code == 422, response.text

    with pytest.raises(ValueError, match="positive integer"):
        BatchReleasePreviewRequest._unit_work_order_ids_are_ids([True])  # type: ignore[list-item]


def test_load_attachable_units_guards_empty_and_oversize_lists(db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    with pytest.raises(HTTPException) as empty:
        load_attachable_units(db_session, 1, housing.id, [], lock=False)
    assert empty.value.status_code == 422
    with pytest.raises(HTTPException) as oversize:
        load_attachable_units(db_session, 1, housing.id, list(range(1, 22)), lock=False)
    assert oversize.value.status_code == 422


def test_create_attach_refuses_when_preview_drops_a_selected_unit(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")

    def _preview_without_units(db, company_id, body):
        planned = preview_batch_release(db, company_id, body)
        planned.work_orders = [row for row in planned.work_orders if row.role != "unit"]
        return planned

    monkeypatch.setattr("app.services.batch_release_create.preview_batch_release", _preview_without_units)
    response = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert response.status_code == 409, response.text
    assert "no longer lists every selected unit" in response.json()["detail"]


def test_create_maps_integrity_error_to_already_in_batch(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")

    def _boom(*_args, **_kwargs):
        raise IntegrityError("INSERT", {}, Exception("unique"))

    monkeypatch.setattr("app.api.endpoints.work_orders.create_batch_release", _boom)
    response = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert response.status_code == 409, response.text
    assert "already in a batch" in response.json()["detail"]
