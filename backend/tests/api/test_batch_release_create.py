"""Batch-release create lands draft jobs for the request's own N. Never hardcodes 4."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.part import Part
from app.models.process_sheet import ProcessSheet, ProcessSheetStep, WOOperationStep
from app.models.routing import Routing, RoutingOperation
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderType
from app.models.work_order_batch import WorkOrderBatch, WorkOrderBatchMember
from app.schemas.batch_release import BatchReleasePreviewOperation, BatchReleasePreviewWorkOrder
from app.services import batch_release_create
from app.services.work_order_state_service import is_batch_pool_work_order
from tests.api.test_batch_release_preview import _rev_j_weld_housing

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _company(db: Session) -> Company:
    company = db.query(Company).filter(Company.id == 1).first()
    if company:
        return company
    company = Company(id=1, name="Batch Co", slug="batch-co", is_active=True)
    db.add(company)
    db.commit()
    return company


def _user(db: Session, role: UserRole = UserRole.ADMIN) -> User:
    _company(db)
    n = _next()
    user = User(
        email=f"batch-{n}@co.test",
        employee_id=f"BAT-{n:05d}",
        first_name="Batch",
        last_name="Lead",
        hashed_password="$2b$12$abcdefghijklmnopqrstuv",
        role=role,
        is_active=True,
        is_superuser=False,
        company_id=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _headers(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def _part(db: Session, *, part_type: str = "manufactured", name: str | None = None) -> Part:
    _company(db)
    n = _next()
    part = Part(
        part_number=f"BAT-{n}",
        name=name or f"Part {n}",
        part_type=part_type,
        unit_of_measure="each",
        standard_cost=1,
        is_active=True,
        is_deleted=False,
        company_id=1,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _center(db: Session) -> WorkCenter:
    n = _next()
    center = WorkCenter(
        code=f"BC{n}",
        name=f"Center {n}",
        work_center_type="brake",
        is_active=True,
        company_id=1,
    )
    db.add(center)
    db.commit()
    db.refresh(center)
    return center


def _routing(db: Session, part: Part, center: WorkCenter, steps: list[str]) -> None:
    routing = Routing(
        part_id=part.id,
        revision="A",
        status="released",
        is_active=True,
        is_deleted=False,
        company_id=1,
    )
    db.add(routing)
    db.flush()
    for index, name in enumerate(steps, start=1):
        db.add(
            RoutingOperation(
                routing_id=routing.id,
                sequence=index * 10,
                operation_number=str(index * 10),
                name=name,
                work_center_id=center.id,
                is_active=True,
                company_id=1,
            )
        )
    db.commit()


def _bom(db: Session, part: Part) -> BOM:
    bom = BOM(part_id=part.id, revision="A", status="released", is_active=True, is_deleted=False, company_id=1)
    db.add(bom)
    db.commit()
    db.refresh(bom)
    return bom


def _line(db: Session, bom: BOM, component: Part, **extra) -> BOMItem:
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=extra.pop("item_number", 10),
        quantity=extra.pop("quantity", 1),
        item_type=extra.pop("item_type", "make"),
        line_type=extra.pop("line_type", "component"),
        sourcing=extra.pop("sourcing", "in_house"),
        scrap_factor=extra.pop("scrap_factor", 0),
        release_mode=extra.pop("release_mode", None),
        release_group=extra.pop("release_group", None),
        work_center_id=extra.pop("work_center_id", None),
        company_id=1,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def _housing(db: Session):
    center = _center(db)
    housing = _part(db, part_type="assembly", name="Housing")
    brake = _part(db, name="Bracket")
    roll = _part(db, name="Shell")
    weld_set = _part(db, part_type="assembly", name="Weld set")
    weld_piece = _part(db, name="Weldment")
    laser = _part(db, name="Blank")
    _routing(db, housing, center, ["Skid Fit", "Fit Up", "Weld Out"])
    _routing(db, brake, center, ["Brake"])
    _routing(db, roll, center, ["Roll"])
    _routing(db, weld_piece, center, ["Weld"])
    housing_bom = _bom(db, housing)
    _line(db, housing_bom, brake, item_number=10, quantity=2, release_mode="batch", release_group="BRAKE")
    _line(
        db, housing_bom, roll, item_number=20, quantity=1, scrap_factor=0.5, release_mode="batch", release_group="ROLL"
    )
    _line(db, housing_bom, weld_set, item_number=30, quantity=1, release_mode="batch", release_group="WELD-SUB")
    _line(db, housing_bom, laser, item_number=40, release_mode="skip")
    set_bom = _bom(db, weld_set)
    _line(db, set_bom, weld_piece, item_number=10, quantity=3, item_type="make")
    return housing, brake, roll, weld_set, weld_piece


def _create(client: TestClient, user: User, housing: Part, n: int, **extra):
    body = {
        "part_id": housing.id,
        "batch_quantity": n,
        "unit_numbers": [f"U-{i}" for i in range(1, n + 1)],
        "customer_po": "PO-9",
        "customer_name": "Miratech",
    }
    body.update(extra)
    return client.post("/api/v1/work-orders/batch-release", headers=_headers(user), json=body)


@pytest.mark.parametrize("n", [2, 4, 20])
def test_create_lands_grouped_children_and_n_unit_drafts(client: TestClient, db_session: Session, n: int):
    user = _user(db_session)
    housing, brake, roll, weld_set, weld_piece = _housing(db_session)
    before_audit = db_session.query(AuditLog).count()

    response = _create(client, user, housing, n)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["batch_quantity"] == n
    children = [row for row in body["work_orders"] if row["role"] == "batch_child"]
    units = [row for row in body["work_orders"] if row["role"] == "unit"]
    assert [row["release_group"] for row in children] == ["BRAKE", "ROLL", "WELD-SUB"]
    assert len(units) == n
    assert [row["unit_number"] for row in units] == [f"U-{i}" for i in range(1, n + 1)]

    by_group = {row["release_group"]: row for row in children}
    assert by_group["BRAKE"]["quantity_ordered"] == n
    assert by_group["BRAKE"]["work_order_type"] == "batch_pool"
    assert by_group["BRAKE"]["part_number"] == brake.part_number
    assert by_group["BRAKE"]["operations"][0]["component_quantity"] == 2 * n
    assert by_group["ROLL"]["operations"][0]["component_quantity"] == 1.5 * n
    assert by_group["ROLL"]["part_number"] == roll.part_number
    assert by_group["WELD-SUB"]["part_number"] == weld_set.part_number
    assert by_group["WELD-SUB"]["operations"][0]["component_quantity"] == 3 * n
    assert by_group["WELD-SUB"]["operations"][0]["part_number"] == weld_piece.part_number

    db_session.expire_all()
    batch = db_session.query(WorkOrderBatch).filter(WorkOrderBatch.id == body["batch_id"]).one()
    assert batch.part_id == housing.id
    assert batch.batch_quantity == n
    members = db_session.query(WorkOrderBatchMember).filter(WorkOrderBatchMember.batch_id == batch.id).all()
    assert len(members) == 3 + n

    created_ids = [row["id"] for row in body["work_orders"]]
    stored = db_session.query(WorkOrder).filter(WorkOrder.id.in_(created_ids)).all()
    assert len(stored) == 3 + n
    assert all(wo.status.value == "draft" for wo in stored)
    assert all(wo.parent_work_order_id is None for wo in stored)
    pool = [wo for wo in stored if wo.work_order_type == WorkOrderType.BATCH_POOL.value]
    unit_rows = [wo for wo in stored if wo.work_order_type == WorkOrderType.PRODUCTION.value]
    assert len(pool) == 3
    assert len(unit_rows) == n
    assert all(wo.sequential_operations is False for wo in pool)
    assert all(wo.bom_id is None for wo in pool)
    assert all(wo.quantity_ordered == n for wo in pool)
    assert all(wo.sequential_operations is True for wo in unit_rows)
    assert all(wo.quantity_ordered == 1 for wo in unit_rows)
    assert all(wo.part_id == housing.id for wo in unit_rows)
    assert all(wo.customer_po == "PO-9" and wo.customer_name == "Miratech" for wo in stored)

    weld_job = next(wo for wo in pool if wo.part_id == weld_set.id)
    db_session.refresh(weld_job)
    assert [op.component_quantity for op in weld_job.operations] == [3 * n]
    assert all(op.sequence == 10 for op in weld_job.operations)

    unit_job = unit_rows[0]
    db_session.refresh(unit_job)
    assert [op.name for op in unit_job.operations] == ["Skid Fit", "Fit Up", "Weld Out"]
    assert all(op.component_part_id is None for op in unit_job.operations)

    assert db_session.query(AuditLog).count() == before_audit + 3 + n

    detail = client.get(f"/api/v1/work-orders/{weld_job.id}", headers=_headers(user))
    assert detail.status_code == 200, detail.text
    assert detail.json()["operations"][0]["component_quantity"] == 3 * n


def test_create_refuses_a_batch_quantity_above_the_cap(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    before = db_session.query(WorkOrder).count()
    response = _create(client, user, housing, 21)
    assert response.status_code == 422
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before
    assert db_session.query(WorkOrderBatch).count() == 0


def test_create_refuses_a_unit_count_mismatch_and_writes_nothing(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    before = db_session.query(WorkOrder).count()
    response = _create(client, user, housing, 4, unit_numbers=["U-1", "U-2"])
    assert response.status_code == 422
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before
    assert db_session.query(WorkOrderBatch).count() == 0


def test_operator_cannot_create_a_batch_release(client: TestClient, db_session: Session):
    user = _user(db_session, UserRole.OPERATOR)
    housing, *_ = _housing(db_session)
    response = _create(client, user, housing, 2)
    assert response.status_code == 403


def test_flat_group_keeps_the_first_member_part_when_that_member_is_a_set(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, _roll, weld_set, weld_piece = _housing(db_session)
    housing_bom = db_session.query(BOM).filter(BOM.part_id == housing.id).one()
    brake_line = (
        db_session.query(BOMItem).filter(BOMItem.bom_id == housing_bom.id, BOMItem.component_part_id == brake.id).one()
    )
    brake_line.item_number = 20
    db_session.add(
        BOMItem(
            bom_id=housing_bom.id,
            component_part_id=weld_set.id,
            item_number=10,
            quantity=1,
            item_type="make",
            line_type="component",
            sourcing="in_house",
            scrap_factor=0,
            release_mode="batch",
            release_group="BRAKE",
            company_id=1,
        )
    )
    db_session.commit()

    response = _create(client, user, housing, 2)
    assert response.status_code == 201, response.text
    brake_child = next(row for row in response.json()["work_orders"] if row["release_group"] == "BRAKE")
    assert brake_child["part_number"] == weld_set.part_number
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == brake_child["id"]).one()
    assert stored.part_id == weld_set.id
    assert stored.part_id != weld_piece.id


def test_flat_group_skips_a_dead_first_member(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    retired = _part(db_session, name="Retired bracket")
    retired.is_active = False
    db_session.commit()
    housing_bom = db_session.query(BOM).filter(BOM.part_id == housing.id).one()
    brake_line = (
        db_session.query(BOMItem).filter(BOMItem.bom_id == housing_bom.id, BOMItem.component_part_id == brake.id).one()
    )
    brake_line.item_number = 20
    db_session.add(
        BOMItem(
            bom_id=housing_bom.id,
            component_part_id=retired.id,
            item_number=10,
            quantity=1,
            item_type="make",
            line_type="component",
            sourcing="in_house",
            scrap_factor=0,
            release_mode="batch",
            release_group="BRAKE",
            company_id=1,
        )
    )
    db_session.commit()

    response = _create(client, user, housing, 2)
    assert response.status_code == 201, response.text
    brake_child = next(row for row in response.json()["work_orders"] if row["release_group"] == "BRAKE")
    assert brake_child["part_number"] == brake.part_number
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == brake_child["id"]).one()
    assert stored.part_id == brake.id
    assert stored.part_id != retired.id


def test_child_operations_snapshot_the_first_routing_step_process_sheet(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    sheet = ProcessSheet(
        sheet_number="PS-BATCH-1",
        title="Brake check",
        revision="A",
        status="released",
        is_active=True,
        company_id=1,
    )
    db_session.add(sheet)
    db_session.flush()
    db_session.add(
        ProcessSheetStep(
            process_sheet_id=sheet.id,
            company_id=1,
            sequence=10,
            label="Angle",
            step_type="measurement",
            is_required=True,
            config={"lsl": 0.98, "nominal": 1.0, "usl": 1.02, "unit": "in", "decimals": 3},
        )
    )
    routing = db_session.query(Routing).filter(Routing.part_id == brake.id).one()
    step = db_session.query(RoutingOperation).filter(RoutingOperation.routing_id == routing.id).one()
    step.process_sheet_id = sheet.id
    db_session.commit()

    response = _create(client, user, housing, 2)
    assert response.status_code == 201, response.text
    brake_child = next(row for row in response.json()["work_orders"] if row["release_group"] == "BRAKE")
    operation = db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == brake_child["id"]).one()
    snapshots = db_session.query(WOOperationStep).filter(WOOperationStep.work_order_operation_id == operation.id).all()
    assert len(snapshots) == 1
    assert snapshots[0].source_sheet_id == sheet.id


def test_hard_delete_refuses_a_batch_member(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    created = _create(client, user, housing, 2)
    assert created.status_code == 201, created.text
    work_order_id = created.json()["work_orders"][0]["id"]
    response = client.delete(
        f"/api/v1/work-orders/{work_order_id}?hard_delete=true",
        headers=_headers(user),
    )
    assert response.status_code == 409
    assert "batch release" in response.json()["detail"]
    assert db_session.query(WorkOrder).filter(WorkOrder.id == work_order_id).one()


def test_duplicate_refuses_a_batch_pool_child(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    created = _create(client, user, housing, 2)
    assert created.status_code == 201, created.text
    child = next(row for row in created.json()["work_orders"] if row["role"] == "batch_child")
    response = client.post(
        f"/api/v1/work-orders/{child['id']}/duplicate",
        headers=_headers(user),
        json={"quantity_ordered": 2},
    )
    assert response.status_code == 409
    assert "batch-pool" in response.json()["detail"]


def test_generic_create_refuses_batch_pool(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    response = client.post(
        "/api/v1/work-orders/?auto_routing=false",
        headers=_headers(user),
        json={"part_id": housing.id, "work_order_type": "batch_pool", "quantity_ordered": 2, "priority": 5},
    )
    assert response.status_code == 422
    assert "batch_pool" in response.text


def test_batch_pool_check_is_false_for_a_missing_work_order():
    assert is_batch_pool_work_order(None) is False


def _preview_then(monkeypatch, mutate):
    real = batch_release_create.preview_batch_release

    def wrapped(db, company_id, body):
        planned = real(db, company_id, body)
        mutate(db, planned)
        return planned

    monkeypatch.setattr(batch_release_create, "preview_batch_release", wrapped)


def test_create_refuses_when_the_housing_disappears_after_preview(client: TestClient, db_session: Session, monkeypatch):
    user = _user(db_session)
    housing, *_ = _housing(db_session)

    def hide_housing(db, planned):
        part = db.query(Part).filter(Part.id == planned.part_id).one()
        part.is_deleted = True
        db.flush()

    _preview_then(monkeypatch, hide_housing)
    before = db_session.query(WorkOrder).count()
    response = _create(client, user, housing, 2)
    assert response.status_code == 404
    assert response.json()["detail"] == "Part not found"
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before
    assert db_session.query(WorkOrderBatch).count() == 0


def test_create_refuses_a_set_part_that_disappears_after_preview(client: TestClient, db_session: Session, monkeypatch):
    user = _user(db_session)
    housing, _brake, _roll, weld_set, _weld_piece = _housing(db_session)

    def hide_set(db, planned):
        part = db.query(Part).filter(Part.id == weld_set.id).one()
        part.is_deleted = True
        db.flush()

    _preview_then(monkeypatch, hide_set)
    before = db_session.query(WorkOrder).count()
    response = _create(client, user, housing, 2)
    assert response.status_code == 404
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before


def test_create_refuses_a_flat_group_whose_members_die_after_preview(
    client: TestClient, db_session: Session, monkeypatch
):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)

    def retire_brake(db, planned):
        part = db.query(Part).filter(Part.id == brake.id).one()
        part.is_active = False
        db.flush()

    _preview_then(monkeypatch, retire_brake)
    before = db_session.query(WorkOrder).count()
    response = _create(client, user, housing, 2)
    assert response.status_code == 409
    assert "no set part" in response.json()["detail"]
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before


def test_flat_group_lookup_returns_none_without_a_group_or_bom(db_session: Session):
    housing, *_ = _housing(db_session)
    assert batch_release_create._flat_group_member_part_id(db_session, 1, housing.id, None) is None
    bom = db_session.query(BOM).filter(BOM.part_id == housing.id).one()
    bom.is_active = False
    db_session.commit()
    assert batch_release_create._flat_group_member_part_id(db_session, 1, housing.id, "BRAKE") is None


def test_create_refuses_a_child_with_no_operations(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    empty_set = _part(db_session, part_type="assembly", name="Empty set")
    _routing(db_session, housing, center, ["Fit Up"])
    housing_bom = _bom(db_session, housing)
    _line(db_session, housing_bom, empty_set, release_mode="batch", release_group="EMPTY")
    _bom(db_session, empty_set)

    response = _create(client, user, housing, 2)
    assert response.status_code == 409
    assert "no operations" in response.json()["detail"]
    db_session.rollback()
    assert db_session.query(WorkOrderBatch).count() == 0


def test_create_refuses_a_child_operation_with_no_work_center(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    brake = _part(db_session, name="Bracket")
    _routing(db_session, housing, center, ["Fit Up"])
    housing_bom = _bom(db_session, housing)
    _line(db_session, housing_bom, brake, release_mode="batch", release_group="BRAKE")

    response = _create(client, user, housing, 2)
    assert response.status_code == 409
    assert "no work center" in response.json()["detail"]
    db_session.rollback()
    assert db_session.query(WorkOrderBatch).count() == 0


def test_create_refuses_a_child_work_center_from_another_company(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, brake, *_ = _housing(db_session)
    db_session.add(Company(id=2, name="Other Shop", slug="batch-other", is_active=True))
    foreign = WorkCenter(
        code="OTH1",
        name="Other brake",
        work_center_type="brake",
        is_active=True,
        company_id=2,
    )
    db_session.add(foreign)
    db_session.flush()
    routing = db_session.query(Routing).filter(Routing.part_id == brake.id).one()
    step = db_session.query(RoutingOperation).filter(RoutingOperation.routing_id == routing.id).one()
    step.work_center_id = foreign.id
    db_session.commit()

    response = _create(client, user, housing, 2)
    assert response.status_code == 409
    assert "not in this company" in response.json()["detail"]
    db_session.rollback()
    assert db_session.query(WorkOrderBatch).count() == 0


def test_process_sheet_lookup_handles_a_missing_or_inactive_routing(db_session: Session):
    assert batch_release_create._first_step_process_sheet_id(None) is None
    center = _center(db_session)
    part = _part(db_session, name="Idle")
    routing = Routing(
        part_id=part.id,
        revision="A",
        status="released",
        is_active=True,
        is_deleted=False,
        company_id=1,
    )
    db_session.add(routing)
    db_session.flush()
    db_session.add(
        RoutingOperation(
            routing_id=routing.id,
            sequence=10,
            operation_number="10",
            name="Idle",
            work_center_id=center.id,
            is_active=False,
            company_id=1,
        )
    )
    db_session.commit()
    db_session.refresh(routing)
    assert batch_release_create._first_step_process_sheet_id(routing) is None


def test_unit_jobs_can_land_without_a_housing_routing(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    brake = _part(db_session, name="Bracket")
    _routing(db_session, brake, center, ["Brake"])
    housing_bom = _bom(db_session, housing)
    _line(db_session, housing_bom, brake, release_mode="batch", release_group="BRAKE")

    response = _create(client, user, housing, 2)
    assert response.status_code == 201, response.text
    units = [row for row in response.json()["work_orders"] if row["role"] == "unit"]
    assert len(units) == 2
    for unit in units:
        stored = db_session.query(WorkOrder).filter(WorkOrder.id == unit["id"]).one()
        db_session.refresh(stored)
        assert stored.operations == []


def test_unit_jobs_skip_an_inactive_housing_step(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    routing = db_session.query(Routing).filter(Routing.part_id == housing.id).one()
    db_session.add(
        RoutingOperation(
            routing_id=routing.id,
            sequence=5,
            operation_number="5",
            name="Retired prep",
            work_center_id=_center(db_session).id,
            is_active=False,
            company_id=1,
        )
    )
    db_session.commit()

    response = _create(client, user, housing, 2)
    assert response.status_code == 201, response.text
    unit = next(row for row in response.json()["work_orders"] if row["role"] == "unit")
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == unit["id"]).one()
    db_session.refresh(stored)
    names = [op.name for op in sorted(stored.operations, key=lambda row: row.sequence)]
    assert names == ["Skid Fit", "Fit Up", "Weld Out"]
    assert "Retired prep" not in names


def test_flat_group_lookup_without_a_release_group_refuses_the_child(db_session: Session):
    housing, *_ = _housing(db_session)
    child = BatchReleasePreviewWorkOrder(
        role="batch_child",
        release_group=None,
        part_id=None,
        part_number=None,
        quantity_ordered=2,
        sequential_operations=False,
        unit_number=None,
        operations=[
            BatchReleasePreviewOperation(
                name="Brake",
                part_number="BRK",
                component_part_id=housing.id,
                component_quantity=2,
                work_center_id=1,
                work_center_name="Brake",
                sequence=10,
            )
        ],
    )
    with pytest.raises(HTTPException) as raised:
        batch_release_create._batch_pool_part(db_session, 1, housing.id, child)
    assert raised.value.status_code == 409
    assert "no set part" in raised.value.detail


def test_create_still_refuses_a_preview_operation_with_no_work_center():
    child = BatchReleasePreviewWorkOrder(
        role="batch_child",
        release_group="BRAKE",
        part_id=None,
        part_number=None,
        quantity_ordered=2,
        sequential_operations=False,
        unit_number=None,
        operations=[
            BatchReleasePreviewOperation(
                name="BRK - Bracket",
                part_number="BRK",
                component_part_id=1,
                component_quantity=2,
                work_center_id=None,
                work_center_name=None,
                sequence=10,
            )
        ],
    )
    with pytest.raises(HTTPException) as raised:
        batch_release_create._assert_child_operations_ready(child)
    assert raised.value.status_code == 409
    assert "no work center" in raised.value.detail


def test_create_synthesizes_an_unrouted_child_from_the_line_then_the_group_default(
    client: TestClient, db_session: Session
):
    user = _user(db_session)
    housing_center = _center(db_session)
    brake = _center(db_session)
    roll = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Brake plate")
    shell = _part(db_session, name="Roll shell")
    _routing(db_session, housing, housing_center, ["Fit Up"])
    bom = _bom(db_session, housing)
    _line(
        db_session,
        bom,
        plate,
        item_number=10,
        quantity=2,
        release_mode="batch",
        release_group="BRAKE",
        work_center_id=brake.id,
    )
    _line(db_session, bom, shell, item_number=20, release_mode="batch", release_group="ROLL")

    response = _create(client, user, housing, 2, group_work_centers={"ROLL": roll.id})
    assert response.status_code == 201, response.text
    children = {row["release_group"]: row for row in response.json()["work_orders"] if row["role"] == "batch_child"}
    assert children["BRAKE"]["operations"][0]["work_center_id"] == brake.id
    assert children["BRAKE"]["operations"][0]["name"] == f"{plate.part_number} - Brake plate"
    assert children["BRAKE"]["operations"][0]["component_quantity"] == 4
    assert children["ROLL"]["operations"][0]["work_center_id"] == roll.id
    assert children["BRAKE"]["work_order_type"] == "batch_pool"

    stored = db_session.query(WorkOrder).filter(WorkOrder.part_id == plate.id).one()
    operation = db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == stored.id).one()
    assert operation.work_center_id == brake.id
    assert operation.component_quantity == 4
    assert operation.sequence == 10
    assert stored.parent_work_order_id is None
    assert stored.work_order_type == WorkOrderType.BATCH_POOL.value
    assert (
        db_session.query(WOOperationStep).filter(WOOperationStep.work_order_operation_id == operation.id).count() == 0
    )


def test_create_persists_a_synthesized_name_cut_to_the_column_length(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="N" * 255)
    _routing(db_session, housing, center, ["Fit Up"])
    bom = _bom(db_session, housing)
    _line(
        db_session,
        bom,
        plate,
        release_mode="batch",
        release_group="BRAKE",
        work_center_id=center.id,
    )

    response = _create(client, user, housing, 1)
    assert response.status_code == 201, response.text
    stored = db_session.query(WorkOrder).filter(WorkOrder.part_id == plate.id).one()
    operation = db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == stored.id).one()
    assert len(operation.name) == 255
    assert operation.name == f"{plate.part_number} - {plate.name}"[:255]


def test_rev_j_weld_sub_create_emits_eleven_subassembly_ops(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, center, subs, flats, leaves = _rev_j_weld_housing(db_session)

    response = _create(client, user, housing, 6)
    assert response.status_code == 201, response.text
    child = next(row for row in response.json()["work_orders"] if row["release_group"] == "WELD-SUB")
    part_numbers = [row["part_number"] for row in child["operations"]]
    assert part_numbers == [sub.part_number for sub in subs] + [flat.part_number for flat in flats]
    assert len(part_numbers) == 11
    assert not any(leaf.part_number in part_numbers for leaf in leaves)

    db_session.expire_all()
    stored = db_session.query(WorkOrder).filter(WorkOrder.id == child["id"]).one()
    operations = (
        db_session.query(WorkOrderOperation)
        .filter(WorkOrderOperation.work_order_id == stored.id)
        .order_by(WorkOrderOperation.id.asc())
        .all()
    )
    assert [row.component_part_id for row in operations] == [sub.id for sub in subs] + [flat.id for flat in flats]
    assert all(row.work_center_id == center.id for row in operations)
    assert all(row.component_quantity == 6 for row in operations)
