"""Batch-release preview writes nothing. Batch size is the request's own N."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.part import Part
from app.models.routing import Routing, RoutingOperation
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _company(db: Session) -> Company:
    company = db.query(Company).filter(Company.id == 1).first()
    if company:
        return company
    company = Company(id=1, name="Preview Co", slug="preview-co", is_active=True)
    db.add(company)
    db.commit()
    return company


def _user(db: Session, role: UserRole = UserRole.ADMIN) -> User:
    _company(db)
    n = _next()
    user = User(
        email=f"preview-{n}@co.test",
        employee_id=f"PRV-{n:05d}",
        first_name="Pre",
        last_name="View",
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
        part_number=f"PRV-{n}",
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
        code=f"WC{n}",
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


def _preview(client: TestClient, user: User, housing: Part, n: int, **extra):
    body = {
        "part_id": housing.id,
        "batch_quantity": n,
        "unit_numbers": [f"U-{i}" for i in range(1, n + 1)],
        "customer_po": "PO-9",
        "customer_name": "Miratech",
    }
    body.update(extra)
    return client.post("/api/v1/work-orders/batch-release/preview", headers=_headers(user), json=body)


@pytest.mark.parametrize("n", [2, 4, 20])
def test_preview_scales_grouped_quantities_and_lists_n_unit_jobs(client: TestClient, db_session: Session, n: int):
    user = _user(db_session)
    housing, brake, roll, weld_set, weld_piece = _housing(db_session)
    before_orders = db_session.query(WorkOrder).count()
    before_audit = db_session.query(AuditLog).count()

    response = _preview(client, user, housing, n)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_quantity"] == n
    children = [row for row in body["work_orders"] if row["role"] == "batch_child"]
    units = [row for row in body["work_orders"] if row["role"] == "unit"]
    assert [row["release_group"] for row in children] == ["BRAKE", "ROLL", "WELD-SUB"]
    assert len(units) == n
    assert [row["unit_number"] for row in units] == [f"U-{i}" for i in range(1, n + 1)]

    by_group = {row["release_group"]: row for row in children}
    assert by_group["BRAKE"]["quantity_ordered"] == n
    assert by_group["BRAKE"]["sequential_operations"] is False
    assert by_group["BRAKE"]["operations"][0]["component_quantity"] == 2 * n
    assert by_group["BRAKE"]["operations"][0]["sequence"] == 10
    assert by_group["BRAKE"]["operations"][0]["part_number"] == brake.part_number
    # Roll quantity is 1 per unit with 50% scrap, times N.
    assert by_group["ROLL"]["operations"][0]["component_quantity"] == 1.5 * n
    assert by_group["ROLL"]["operations"][0]["part_number"] == roll.part_number
    assert by_group["WELD-SUB"]["part_number"] == weld_set.part_number
    assert by_group["WELD-SUB"]["operations"][0]["part_number"] == weld_piece.part_number
    assert by_group["WELD-SUB"]["operations"][0]["component_quantity"] == 3 * n

    for unit in units:
        assert unit["quantity_ordered"] == 1
        assert unit["sequential_operations"] is True
        assert unit["part_number"] == housing.part_number
        assert [step["name"] for step in unit["operations"]] == ["Skid Fit", "Fit Up", "Weld Out"]

    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before_orders
    assert db_session.query(AuditLog).count() == before_audit


def test_unit_count_must_match_batch_quantity(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    response = _preview(client, user, housing, 4, unit_numbers=["U-1", "U-2"])
    assert response.status_code == 422
    db_session.rollback()
    assert db_session.query(WorkOrder).filter(WorkOrder.part_id == housing.id).count() == 0


def test_operator_cannot_preview(client: TestClient, db_session: Session):
    user = _user(db_session, UserRole.OPERATOR)
    housing, *_ = _housing(db_session)
    response = _preview(client, user, housing, 2)
    assert response.status_code == 403


def test_unset_make_line_is_a_warning_not_a_job(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly")
    loose = _part(db_session)
    _routing(db_session, housing, center, ["Fit Up"])
    bom = _bom(db_session, housing)
    _line(db_session, bom, loose, release_mode=None)
    response = _preview(client, user, housing, 2)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["role"] for row in body["work_orders"]] == ["unit", "unit"]
    assert any(warning["code"] == "unset_make_line" for warning in body["warnings"])
