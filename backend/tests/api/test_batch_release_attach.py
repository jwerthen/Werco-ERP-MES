"""Batch release can attach existing draft unit work orders instead of minting them."""

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.endpoints.work_orders import _batch_member_unique_conflict
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.operational_event import OperationalEvent
from app.models.part import Part
from app.models.process_sheet import ProcessSheet, WOOperationStep
from app.models.time_entry import TimeEntry
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.models.work_order_batch import WorkOrderBatch, WorkOrderBatchMember
from app.schemas.batch_release import BatchReleasePreviewRequest
from app.services.batch_release_attach import load_attachable_units
from app.services.batch_release_preview import exploded_batch_set_ids, preview_batch_release
from tests.api.kiosk_test_helpers import user_headers
from tests.api.test_batch_release_create import (
    _bom,
    _center,
    _headers,
    _housing,
    _line,
    _part,
    _routing,
    _user,
)
from tests.api.test_batch_release_preview import _rev_j_weld_housing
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
        raise IntegrityError(
            "INSERT",
            {},
            Exception("UNIQUE constraint failed: work_order_batch_members.work_order_id"),
        )

    monkeypatch.setattr("app.api.endpoints.work_orders.create_batch_release", _boom)
    response = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert response.status_code == 409, response.text
    assert "already in a batch" in response.json()["detail"]
    assert _batch_member_unique_conflict(
        IntegrityError(
            "INSERT",
            {},
            Exception('duplicate key value violates unique constraint "uq_work_order_batch_members_work_order"'),
        )
    )


def test_create_does_not_relabel_unrelated_integrity_errors(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    unit = _draft_unit(client, user, housing, "1")

    def _boom(*_args, **_kwargs):
        raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr("app.api.endpoints.work_orders.create_batch_release", _boom)
    with pytest.raises(IntegrityError):
        client.post(
            "/api/v1/work-orders/batch-release",
            headers=_headers(user),
            json=_attach_body(housing, [unit["id"]]),
        )

    with pytest.raises(IntegrityError):
        client.post(
            "/api/v1/work-orders/batch-release",
            headers=_headers(user),
            json={
                "part_id": housing.id,
                "batch_quantity": 1,
                "unit_numbers": ["U-1"],
                "customer_po": "A040499",
                "customer_name": "Miratech",
            },
        )


def _auto_routed_unit(client: TestClient, user: User, housing: Part, unit_number: str) -> dict:
    response = client.post(
        "/api/v1/work-orders/",
        headers=_headers(user),
        json={
            "part_id": housing.id,
            "quantity_ordered": 1,
            "unit_number": unit_number,
            "priority": 5,
            "customer_po": "A040499",
            "customer_name": "Miratech",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_attach_strips_unworked_auto_routed_component_steps(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, roll, _weld_set, weld_piece = _housing(db_session)
    skip_line = (
        db_session.query(BOMItem)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .filter(BOM.part_id == housing.id, BOMItem.release_mode == "skip")
        .one()
    )
    laser = db_session.query(Part).filter(Part.id == skip_line.component_part_id).one()
    work_center = db_session.query(WorkCenter).filter(WorkCenter.company_id == 1).first()
    assert work_center is not None
    _routing(db_session, laser, work_center, ["Laser"])

    unit = _auto_routed_unit(client, user, housing, "1")
    stored_ops = (
        db_session.query(WorkOrderOperation)
        .filter(WorkOrderOperation.work_order_id == unit["id"])
        .order_by(WorkOrderOperation.sequence.asc())
        .all()
    )
    component_ids = {row.component_part_id for row in stored_ops if row.component_part_id}
    assert {brake.id, roll.id, weld_piece.id, laser.id} <= component_ids
    housing_names = [row.name for row in stored_ops if row.component_part_id is None]
    assert housing_names == ["Skid Fit", "Fit Up", "Weld Out"]

    brake_op = next(row for row in stored_ops if row.component_part_id == brake.id)
    sheet = ProcessSheet(
        sheet_number="PS-ATTACH-1",
        title="Attach snapshot",
        revision="A",
        status="released",
        is_active=True,
        company_id=1,
    )
    db_session.add(sheet)
    db_session.flush()
    snapshot = WOOperationStep(
        company_id=1,
        work_order_operation_id=brake_op.id,
        source_sheet_id=sheet.id,
        source_sheet_revision=sheet.revision,
        sequence=10,
        label="Brake check",
        step_type="checkbox",
        is_required=True,
    )
    db_session.add(snapshot)
    db_session.commit()
    snapshot_id = snapshot.id

    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert preview.status_code == 200, preview.text
    preview_unit = next(row for row in preview.json()["work_orders"] if row["role"] == "unit")
    preview_component_ids = {row["component_part_id"] for row in preview_unit["operations"] if row["component_part_id"]}
    preview_names = [row["name"] for row in preview_unit["operations"]]
    assert brake.id not in preview_component_ids
    assert roll.id not in preview_component_ids
    assert weld_piece.id not in preview_component_ids
    assert laser.id in preview_component_ids
    assert preview_names[-3:] == ["Skid Fit", "Fit Up", "Weld Out"]
    assert any(row["code"] == "attach_strips_overlapping_operations" for row in preview.json()["warnings"])

    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    remaining = (
        db_session.query(WorkOrderOperation)
        .filter(WorkOrderOperation.work_order_id == unit["id"])
        .order_by(WorkOrderOperation.sequence.asc())
        .all()
    )
    remaining_components = {row.component_part_id for row in remaining if row.component_part_id}
    assert brake.id not in remaining_components
    assert roll.id not in remaining_components
    assert weld_piece.id not in remaining_components
    assert laser.id in remaining_components
    assert [row.name for row in remaining if row.component_part_id is None] == ["Skid Fit", "Fit Up", "Weld Out"]
    attached = db_session.query(WorkOrder).filter(WorkOrder.id == unit["id"]).one()
    assert attached.current_operation_id is None
    assert db_session.query(WOOperationStep).filter(WOOperationStep.id == snapshot_id).first() is None


def test_attach_clears_current_operation_when_it_points_at_a_stripped_step(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    unit = _auto_routed_unit(client, user, housing, "1")
    brake_op = (
        db_session.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_order_id == unit["id"],
            WorkOrderOperation.component_part_id == brake.id,
        )
        .one()
    )
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == unit["id"]).one()
    stored.current_operation_id = brake_op.id
    db_session.commit()

    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    attached = db_session.query(WorkOrder).filter(WorkOrder.id == unit["id"]).one()
    assert attached.current_operation_id is None


def test_attach_refuses_when_an_overlapping_step_has_recorded_work(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    unit = _auto_routed_unit(client, user, housing, "1")
    brake_op = (
        db_session.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_order_id == unit["id"],
            WorkOrderOperation.component_part_id == brake.id,
        )
        .one()
    )
    db_session.add(
        TimeEntry(
            company_id=1,
            user_id=user.id,
            work_order_id=unit["id"],
            operation_id=brake_op.id,
            clock_in=datetime.now(timezone.utc),
        )
    )
    db_session.commit()

    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert preview.status_code == 409, preview.text
    assert "recorded work" in preview.json()["detail"]
    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert created.status_code == 409, created.text
    db_session.expire_all()
    still = (
        db_session.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_order_id == unit["id"],
            WorkOrderOperation.component_part_id == brake.id,
        )
        .one()
    )
    assert still.id == brake_op.id


def test_attach_refuses_when_an_overlapping_step_has_a_shop_floor_event(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    unit = _auto_routed_unit(client, user, housing, "1")
    brake_op = (
        db_session.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_order_id == unit["id"],
            WorkOrderOperation.component_part_id == brake.id,
        )
        .one()
    )
    db_session.add(
        OperationalEvent(
            company_id=1,
            event_type="operation_ready",
            source_module="shop_floor",
            work_order_id=unit["id"],
            operation_id=brake_op.id,
        )
    )
    db_session.commit()

    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert preview.status_code == 409, preview.text
    assert "recorded work" in preview.json()["detail"]


def test_attach_strips_routed_steps_of_a_set_inside_a_multi_line_group(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Plate")
    weld_set = _part(db_session, part_type="assembly", name="Weld set")
    weld_piece = _part(db_session, name="Weldment")
    _routing(db_session, housing, center, ["Fit Up"])
    _routing(db_session, plate, center, ["Brake"])
    _routing(db_session, weld_set, center, ["Weld set"])
    _routing(db_session, weld_piece, center, ["Weld"])
    housing_bom = _bom(db_session, housing)
    _line(db_session, housing_bom, plate, item_number=10, release_mode="batch", release_group="WELD-SUB")
    _line(db_session, housing_bom, weld_set, item_number=20, release_mode="batch", release_group="WELD-SUB")
    set_bom = _bom(db_session, weld_set)
    _line(db_session, set_bom, weld_piece, item_number=10, quantity=1, item_type="make")

    unit = _auto_routed_unit(client, user, housing, "1")
    stored_ids = {
        row.component_part_id
        for row in db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == unit["id"])
        if row.component_part_id
    }
    assert {plate.id, weld_set.id, weld_piece.id} <= stored_ids

    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert preview.status_code == 200, preview.text
    child = next(row for row in preview.json()["work_orders"] if row["role"] == "batch_child")
    assert child["part_id"] is None
    child_ids = {row["component_part_id"] for row in child["operations"]}
    assert child_ids == {plate.id, weld_set.id}
    preview_unit = next(row for row in preview.json()["work_orders"] if row["role"] == "unit")
    preview_ids = {row["component_part_id"] for row in preview_unit["operations"] if row["component_part_id"]}
    assert weld_set.id not in preview_ids
    assert plate.id not in preview_ids
    assert weld_piece.id in preview_ids

    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    remaining_ids = {
        row.component_part_id
        for row in db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == unit["id"])
        if row.component_part_id
    }
    assert weld_set.id not in remaining_ids
    assert plate.id not in remaining_ids
    assert weld_piece.id in remaining_ids


def test_attach_strips_exploded_unrouted_set_and_its_make_leaves(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Plate")
    weld_set = _part(db_session, part_type="assembly", name="Weld set")
    weld_piece = _part(db_session, name="Weldment")
    _routing(db_session, housing, center, ["Fit Up"])
    _routing(db_session, plate, center, ["Brake"])
    _routing(db_session, weld_piece, center, ["Weld"])
    housing_bom = _bom(db_session, housing)
    _line(db_session, housing_bom, plate, item_number=10, release_mode="batch", release_group="WELD-SUB")
    _line(db_session, housing_bom, weld_set, item_number=20, release_mode="batch", release_group="WELD-SUB")
    set_bom = _bom(db_session, weld_set)
    _line(db_session, set_bom, weld_piece, item_number=10, quantity=1, item_type="make")

    unit = _auto_routed_unit(client, user, housing, "1")
    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert preview.status_code == 200, preview.text
    child = next(row for row in preview.json()["work_orders"] if row["role"] == "batch_child")
    child_ids = {row["component_part_id"] for row in child["operations"]}
    assert child_ids == {plate.id, weld_piece.id}
    preview_unit = next(row for row in preview.json()["work_orders"] if row["role"] == "unit")
    preview_ids = {row["component_part_id"] for row in preview_unit["operations"] if row["component_part_id"]}
    assert weld_set.id not in preview_ids
    assert plate.id not in preview_ids
    assert weld_piece.id not in preview_ids

    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, [unit["id"]]),
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    remaining_ids = {
        row.component_part_id
        for row in db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == unit["id"])
        if row.component_part_id
    }
    assert weld_set.id not in remaining_ids
    assert plate.id not in remaining_ids
    assert weld_piece.id not in remaining_ids


def test_exploded_batch_set_ids_skips_sets_the_child_does_not_explode(db_session: Session):
    housing = _part(db_session, part_type="assembly", name="Housing")
    assert exploded_batch_set_ids(db_session, 1, housing.id) == set()

    live_set = _part(db_session, part_type="assembly", name="Live set")
    live_piece = _part(db_session, name="Live piece")
    empty_set = _part(db_session, part_type="assembly", name="Empty set")
    dead_set = _part(db_session, part_type="assembly", name="Dead set")
    dead_make_set = _part(db_session, part_type="assembly", name="Dead make set")
    dead_piece = _part(db_session, name="Dead piece")
    flat = _part(db_session, name="Flat")
    skipped = _part(db_session, part_type="assembly", name="Skipped set")
    foreign = Part(
        part_number="FOREIGN-SET",
        name="Foreign set",
        part_type="assembly",
        unit_of_measure="each",
        standard_cost=1,
        is_active=True,
        is_deleted=False,
        company_id=COMPANY_B,
    )
    db_session.add(foreign)
    db_session.commit()
    db_session.refresh(foreign)
    housing_bom = _bom(db_session, housing)
    routed_set = _part(db_session, part_type="assembly", name="Routed set")
    routed_piece = _part(db_session, name="Routed piece")
    lined_set = _part(db_session, part_type="assembly", name="Lined set")
    lined_piece = _part(db_session, name="Lined piece")
    center = _center(db_session)
    _routing(db_session, routed_set, center, ["Weld set"])
    _line(db_session, housing_bom, live_set, item_number=10, release_mode="batch", release_group="WELD-SUB")
    _line(db_session, housing_bom, flat, item_number=20, release_mode="batch", release_group="WELD-SUB")
    _line(db_session, housing_bom, routed_set, item_number=80, release_mode="batch", release_group="WELD-SUB")
    _line(
        db_session,
        housing_bom,
        lined_set,
        item_number=90,
        release_mode="batch",
        release_group="WELD-SUB",
        work_center_id=center.id,
    )
    _line(db_session, _bom(db_session, routed_set), routed_piece, item_number=10, item_type="make")
    _line(db_session, _bom(db_session, lined_set), lined_piece, item_number=10, item_type="make")
    _line(db_session, housing_bom, empty_set, item_number=30, release_mode="batch", release_group="EMPTY")
    _line(db_session, housing_bom, dead_set, item_number=40, release_mode="batch", release_group="DEAD")
    _line(db_session, housing_bom, dead_make_set, item_number=50, release_mode="batch", release_group="DEAD-MAKE")
    _line(db_session, housing_bom, skipped, item_number=60, release_mode="skip")
    _line(db_session, housing_bom, foreign, item_number=70, release_mode="batch", release_group="FOREIGN")
    _line(db_session, _bom(db_session, live_set), live_piece, item_number=10, item_type="make")
    _bom(db_session, empty_set)
    _line(db_session, _bom(db_session, dead_set), live_piece, item_number=10, item_type="make")
    _line(db_session, _bom(db_session, dead_make_set), dead_piece, item_number=10, item_type="make")
    _line(db_session, _bom(db_session, skipped), live_piece, item_number=10, item_type="make")
    dead_set.is_deleted = True
    dead_piece.is_active = False
    db_session.commit()

    assert exploded_batch_set_ids(db_session, 1, housing.id) == {live_set.id}


def test_exploded_batch_set_ids_keeps_a_subassembly_when_one_repeat_line_has_a_work_center(
    db_session: Session,
):
    housing = _part(db_session, part_type="assembly", name="Housing")
    weld_sub = _part(db_session, part_type="assembly", name="Weld sub")
    leaf = _part(db_session, name="Leaf")
    center = _center(db_session)
    housing_bom = _bom(db_session, housing)
    _line(
        db_session,
        housing_bom,
        weld_sub,
        item_number=10,
        release_mode="batch",
        release_group="WELD-SUB",
        work_center_id=center.id,
    )
    _line(db_session, housing_bom, weld_sub, item_number=20, release_mode="batch", release_group="WELD-SUB")
    _line(db_session, _bom(db_session, weld_sub), leaf, item_number=10, item_type="make")

    assert exploded_batch_set_ids(db_session, 1, housing.id) == set()


def test_rev_j_attach_links_draft_units_and_strips_subassemblies_not_leaves(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, _center_row, subs, flats, leaves = _rev_j_weld_housing(db_session, route_components=True)
    units = [_auto_routed_unit(client, user, housing, str(index)) for index in range(1, 7)]
    unit_ids = [row["id"] for row in units]
    stored_ids = {
        row.component_part_id
        for row in db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == unit_ids[0])
        if row.component_part_id
    }
    assert {sub.id for sub in subs} <= stored_ids
    assert {flat.id for flat in flats} <= stored_ids
    assert {leaf.id for leaf in leaves} <= stored_ids

    preview = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json=_attach_body(housing, unit_ids),
    )
    assert preview.status_code == 200, preview.text
    child = next(row for row in preview.json()["work_orders"] if row["release_group"] == "WELD-SUB")
    assert [row["part_number"] for row in child["operations"]] == [sub.part_number for sub in subs] + [
        flat.part_number for flat in flats
    ]
    preview_unit = next(row for row in preview.json()["work_orders"] if row["work_order_id"] == unit_ids[0])
    preview_ids = {row["component_part_id"] for row in preview_unit["operations"] if row["component_part_id"]}
    assert not ({sub.id for sub in subs} & preview_ids)
    assert not ({flat.id for flat in flats} & preview_ids)
    assert {leaf.id for leaf in leaves} <= preview_ids

    created = client.post(
        "/api/v1/work-orders/batch-release",
        headers=_headers(user),
        json=_attach_body(housing, unit_ids),
    )
    assert created.status_code == 201, created.text
    attached = [row for row in created.json()["work_orders"] if row["role"] == "unit"]
    assert [row["id"] for row in attached] == unit_ids
    db_session.expire_all()
    remaining_ids = {
        row.component_part_id
        for row in db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == unit_ids[0])
        if row.component_part_id
    }
    assert not ({sub.id for sub in subs} & remaining_ids)
    assert not ({flat.id for flat in flats} & remaining_ids)
    assert {leaf.id for leaf in leaves} <= remaining_ids
