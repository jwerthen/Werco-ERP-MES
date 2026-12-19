"""Batch-release preview writes nothing. Batch size is the request's own N."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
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
from app.schemas.batch_release import BatchReleasePreviewRequest
from app.services import batch_release_preview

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


def test_batch_quantity_above_the_cap_is_refused(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    response = _preview(client, user, housing, 21)
    assert response.status_code == 422
    db_session.rollback()
    assert db_session.query(WorkOrder).filter(WorkOrder.part_id == housing.id).count() == 0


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


def test_unit_labels_must_be_unique_short_text(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    for labels in (["", "U-2"], ["U-1", "U-1"], ["x" * 51, "U-2"]):
        response = _preview(client, user, housing, 2, unit_numbers=labels)
        assert response.status_code == 422, response.text
    with pytest.raises(ValidationError):
        BatchReleasePreviewRequest(part_id=housing.id, batch_quantity=1, unit_numbers=[1])
    with pytest.raises(ValueError, match="text"):
        BatchReleasePreviewRequest._unit_numbers_are_labels([1])


def test_missing_part_and_missing_bom_are_refused(client: TestClient, db_session: Session):
    user = _user(db_session)
    missing = client.post(
        "/api/v1/work-orders/batch-release/preview",
        headers=_headers(user),
        json={"part_id": 9_999_999, "batch_quantity": 1, "unit_numbers": ["U-1"]},
    )
    assert missing.status_code == 404
    bare = _part(db_session, part_type="assembly")
    no_bom = _preview(client, user, bare, 1)
    assert no_bom.status_code == 409


def test_warning_paths_still_write_nothing(client: TestClient, db_session: Session, monkeypatch):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Bare housing")
    bom = _bom(db_session, housing)

    dead = _part(db_session, name="Dead blank")
    dead.is_active = False
    db_session.commit()
    _line(db_session, bom, dead, item_number=10, release_mode="batch", release_group="DEAD")

    stray = _part(db_session, name="Stray")
    _routing(db_session, stray, center, ["Cut"])
    _line(db_session, bom, stray, item_number=20, release_mode="batch", release_group="STRAY")

    twin = _part(db_session, name="Twin")
    _routing(db_session, twin, center, ["Brake", "Deburr"])
    _line(db_session, bom, twin, item_number=30, quantity=1, release_mode="batch", release_group="TWIN")
    _line(db_session, bom, twin, item_number=40, quantity=2, release_mode="batch", release_group="TWIN")

    bare_set = _part(db_session, part_type="assembly", name="Bare set")
    _line(
        db_session,
        bom,
        bare_set,
        item_number=50,
        release_mode="batch",
        release_group="BARE-SET",
        work_center_id=center.id,
    )

    empty_set = _part(db_session, part_type="assembly", name="Empty set")
    _line(db_session, bom, empty_set, item_number=60, release_mode="batch", release_group="EMPTY-SET")
    empty_bom = _bom(db_session, empty_set)
    bought = _part(db_session, part_type="purchased", name="Bolt")
    _line(db_session, empty_bom, bought, item_number=10, item_type="buy", sourcing="outsourced")

    dead_set = _part(db_session, part_type="assembly", name="Dead set")
    _line(db_session, bom, dead_set, item_number=70, release_mode="batch", release_group="DEAD-SET")
    dead_set_bom = _bom(db_session, dead_set)
    retired = _part(db_session, name="Retired piece")
    retired.is_deleted = True
    retired.is_active = False
    db_session.commit()
    _line(db_session, dead_set_bom, retired, item_number=10, item_type="make")

    unrouted = _part(db_session, name="Unrouted")
    _line(
        db_session,
        bom,
        unrouted,
        item_number=80,
        release_mode="batch",
        release_group="UNROUTED",
        work_center_id=center.id,
    )

    # The CHECK refuses a batch line with no group. The preview still skips one if a
    # read ever returns it, so the branch is exercised on the loaded row.
    real_lines = batch_release_preview._lines

    def lines_with_a_blank_group(db, loaded_bom, company_id):
        rows = real_lines(db, loaded_bom, company_id)
        if loaded_bom.id == bom.id:
            for row in rows:
                if row.component_part_id == stray.id:
                    row.release_group = None
        return rows

    monkeypatch.setattr(batch_release_preview, "_lines", lines_with_a_blank_group)

    before_orders = db_session.query(WorkOrder).count()
    response = _preview(client, user, housing, 2)
    assert response.status_code == 200, response.text
    body = response.json()
    codes = {warning["code"] for warning in body["warnings"]}
    assert {
        "dead_component",
        "set_line_without_child_bom",
        "no_released_routing",
        "extra_routing_steps",
        "empty_group",
    } <= codes
    assert all(row["release_group"] != "STRAY" for row in body["work_orders"])
    twin_job = next(row for row in body["work_orders"] if row["release_group"] == "TWIN")
    assert twin_job["operations"][0]["component_quantity"] == 6
    assert twin_job["operations"][0]["name"].endswith("Brake")
    synthesized = next(row for row in body["work_orders"] if row["release_group"] == "UNROUTED")
    assert synthesized["operations"][0]["name"] == f"{unrouted.part_number} - Unrouted"
    assert synthesized["operations"][0]["work_center_id"] == center.id
    units = [row for row in body["work_orders"] if row["role"] == "unit"]
    assert len(units) == 2
    assert units[0]["operations"] == []
    db_session.rollback()
    assert db_session.query(WorkOrder).count() == before_orders


def test_missing_routing_and_work_center_is_a_validation_error(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Plate")
    _routing(db_session, housing, center, ["Fit Up"])
    bom = _bom(db_session, housing)
    _line(db_session, bom, plate, release_mode="batch", release_group="BRAKE")

    response = _preview(client, user, housing, 2)
    assert response.status_code == 409
    assert "no released routing and no work center" in response.json()["detail"]
    assert "BRAKE" in response.json()["detail"]


def test_group_default_and_line_work_center_synthesize_without_a_routing(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing_center = _center(db_session)
    brake = _center(db_session)
    roll = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Brake plate")
    shell = _part(db_session, name="Roll shell")
    routed = _part(db_session, name="Routed plate")
    _routing(db_session, housing, housing_center, ["Fit Up"])
    _routing(db_session, routed, housing_center, ["Brake step"])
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
    _line(db_session, bom, routed, item_number=30, release_mode="batch", release_group="BRAKE")

    response = _preview(
        client,
        user,
        housing,
        2,
        group_work_centers={"roll": roll.id, "BRAKE": housing_center.id},
    )
    assert response.status_code == 200, response.text
    children = {row["release_group"]: row for row in response.json()["work_orders"] if row["role"] == "batch_child"}
    brake_ops = {row["part_number"]: row for row in children["BRAKE"]["operations"]}
    assert brake_ops[plate.part_number]["name"] == f"{plate.part_number} - Brake plate"
    assert brake_ops[plate.part_number]["work_center_id"] == brake.id
    assert brake_ops[plate.part_number]["component_quantity"] == 4
    assert brake_ops[routed.part_number]["name"].endswith("Brake step")
    assert brake_ops[routed.part_number]["work_center_id"] == housing_center.id
    assert children["ROLL"]["operations"][0]["work_center_id"] == roll.id
    assert children["ROLL"]["operations"][0]["name"] == f"{shell.part_number} - Roll shell"
    assert any(warning["code"] == "synthesized_operation" for warning in response.json()["warnings"])


def test_foreign_group_default_is_refused(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly")
    plate = _part(db_session)
    _routing(db_session, housing, center, ["Fit Up"])
    bom = _bom(db_session, housing)
    _line(db_session, bom, plate, release_mode="batch", release_group="BRAKE")
    db_session.add(Company(id=2, name="Other Shop", slug="preview-other", is_active=True))
    foreign = WorkCenter(code="OTH9", name="Other", work_center_type="brake", is_active=True, company_id=2)
    db_session.add(foreign)
    db_session.commit()

    response = _preview(client, user, housing, 1, group_work_centers={"BRAKE": foreign.id})
    assert response.status_code == 409
    assert "not in this company" in response.json()["detail"]


def test_group_work_center_keys_are_normalized(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, *_ = _housing(db_session)
    omitted = BatchReleasePreviewRequest(
        part_id=housing.id, batch_quantity=1, unit_numbers=["U-1"], group_work_centers=None
    )
    assert omitted.group_work_centers is None
    response = _preview(client, user, housing, 1, group_work_centers={" ": 1})
    assert response.status_code == 422
    bad_id = _preview(client, user, housing, 1, group_work_centers={"BRAKE": 0})
    assert bad_id.status_code == 422
    unnamed = _preview(client, user, housing, 1, group_work_centers={"---": 1})
    assert unnamed.status_code == 422
    too_long = _preview(client, user, housing, 1, group_work_centers={"A" * 51: 1})
    assert too_long.status_code == 422
    with pytest.raises(ValueError, match="work center id"):
        BatchReleasePreviewRequest._group_work_centers_are_ids({"BRAKE": True})


def test_foreign_line_work_center_is_refused_when_there_is_no_routing(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly")
    plate = _part(db_session, name="Plate")
    _routing(db_session, housing, center, ["Fit Up"])
    bom = _bom(db_session, housing)
    db_session.add(Company(id=2, name="Other Shop", slug="preview-line-other", is_active=True))
    foreign = WorkCenter(code="OTH8", name="Other line", work_center_type="brake", is_active=True, company_id=2)
    db_session.add(foreign)
    db_session.commit()
    _line(
        db_session,
        bom,
        plate,
        release_mode="batch",
        release_group="BRAKE",
        work_center_id=foreign.id,
    )

    response = _preview(client, user, housing, 1)
    assert response.status_code == 409
    assert "not in this company" in response.json()["detail"]


def test_repeated_unrouted_part_keeps_one_operation_when_the_work_center_matches(
    client: TestClient, db_session: Session
):
    user = _user(db_session)
    housing_center = _center(db_session)
    brake = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Plate")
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
    _line(
        db_session,
        bom,
        plate,
        item_number=20,
        quantity=3,
        release_mode="batch",
        release_group="BRAKE",
        work_center_id=brake.id,
    )

    response = _preview(client, user, housing, 1)
    assert response.status_code == 200, response.text
    child = next(row for row in response.json()["work_orders"] if row["release_group"] == "BRAKE")
    assert len(child["operations"]) == 1
    assert child["operations"][0]["component_quantity"] == 5
    assert child["operations"][0]["work_center_id"] == brake.id


def test_repeated_unrouted_part_with_different_work_centers_is_refused(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing_center = _center(db_session)
    brake = _center(db_session)
    roll = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Plate")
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
    _line(
        db_session,
        bom,
        plate,
        item_number=20,
        quantity=3,
        release_mode="batch",
        release_group="BRAKE",
        work_center_id=roll.id,
    )

    response = _preview(client, user, housing, 1)
    assert response.status_code == 409
    assert "different work centers" in response.json()["detail"]
    assert plate.part_number in response.json()["detail"]


def test_line_work_center_that_disagrees_with_the_group_default_is_refused(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing_center = _center(db_session)
    brake = _center(db_session)
    roll = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    plate = _part(db_session, name="Plate")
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
    _line(db_session, bom, plate, item_number=20, quantity=3, release_mode="batch", release_group="BRAKE")

    response = _preview(client, user, housing, 1, group_work_centers={"BRAKE": roll.id})
    assert response.status_code == 409
    assert "different work centers" in response.json()["detail"]


def test_exploded_sets_refuse_the_same_unrouted_part_on_different_work_centers(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing_center = _center(db_session)
    brake = _center(db_session)
    roll = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    left = _part(db_session, part_type="assembly", name="Left set")
    right = _part(db_session, part_type="assembly", name="Right set")
    plate = _part(db_session, name="Shared plate")
    _routing(db_session, housing, housing_center, ["Fit Up"])
    housing_bom = _bom(db_session, housing)
    left_bom = _bom(db_session, left)
    right_bom = _bom(db_session, right)
    _line(db_session, housing_bom, left, item_number=10, release_mode="batch", release_group="BRAKE")
    _line(db_session, housing_bom, right, item_number=20, release_mode="batch", release_group="BRAKE")
    _line(db_session, left_bom, plate, item_number=10, quantity=2, work_center_id=brake.id)
    _line(db_session, right_bom, plate, item_number=10, quantity=3, work_center_id=roll.id)

    response = _preview(client, user, housing, 1)
    assert response.status_code == 409
    assert "different work centers" in response.json()["detail"]
    assert plate.part_number in response.json()["detail"]


def test_synthesized_operation_name_is_cut_to_the_column_length(client: TestClient, db_session: Session):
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

    response = _preview(client, user, housing, 1)
    assert response.status_code == 200, response.text
    child = next(row for row in response.json()["work_orders"] if row["release_group"] == "BRAKE")
    name = child["operations"][0]["name"]
    assert len(name) == 255
    assert name.startswith(f"{plate.part_number} - ")
    assert name == f"{plate.part_number} - {plate.name}"[:255]


def _rev_j_weld_housing(db: Session, *, route_components: bool = False):
    """Nine weld subassemblies with child BOMs (34 leaves) plus two flat leaves.

    Every housing Batch line is WELD-SUB and names the same work center. By default
    the leaves have no routing and no work center, matching M3-80S-70S-30PF-J Rev J.
    ``route_components`` gives the subassemblies, flats, and leaves a released
    routing so an auto-routed unit job carries those component steps.
    """
    center = _center(db)
    housing = _part(db, part_type="assembly", name="Housing Rev J")
    _routing(db, housing, center, ["Fit Up"])
    bom = _bom(db, housing)
    subs = []
    leaves = []
    for index in range(9):
        sub = _part(db, part_type="assembly", name=f"Weld sub {index}")
        if route_components:
            _routing(db, sub, center, ["Weld sub"])
        _line(
            db,
            bom,
            sub,
            item_number=(index + 1) * 10,
            release_mode="batch",
            release_group="WELD-SUB",
            work_center_id=center.id,
        )
        sub_bom = _bom(db, sub)
        leaf_count = 4 if index < 7 else 3
        for leaf_index in range(leaf_count):
            leaf = _part(db, name=f"Leaf {index}-{leaf_index}")
            if route_components:
                _routing(db, leaf, center, ["Weld leaf"])
            _line(db, sub_bom, leaf, item_number=(leaf_index + 1) * 10, item_type="make")
            leaves.append(leaf)
        subs.append(sub)
    flats = []
    for index in range(2):
        flat = _part(db, name=f"Flat weld {index}")
        if route_components:
            _routing(db, flat, center, ["Weld flat"])
        _line(
            db,
            bom,
            flat,
            item_number=100 + index * 10,
            release_mode="batch",
            release_group="WELD-SUB",
            work_center_id=center.id,
        )
        flats.append(flat)
    return housing, center, subs, flats, leaves


def test_routed_or_work_centered_batch_subassembly_does_not_explode_its_child_bom(
    client: TestClient, db_session: Session
):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    by_routing = _part(db_session, part_type="assembly", name="Routed sub")
    by_center = _part(db_session, part_type="assembly", name="Centered sub")
    leaf = _part(db_session, name="Hidden leaf")
    _routing(db_session, housing, center, ["Fit Up"])
    _routing(db_session, by_routing, center, ["Weld sub"])
    bom = _bom(db_session, housing)
    _line(db_session, bom, by_routing, item_number=10, release_mode="batch", release_group="WELD-SUB")
    _line(
        db_session,
        bom,
        by_center,
        item_number=20,
        release_mode="batch",
        release_group="WELD-SUB",
        work_center_id=center.id,
    )
    _line(db_session, _bom(db_session, by_routing), leaf, item_number=10, item_type="make")
    _line(db_session, _bom(db_session, by_center), leaf, item_number=10, item_type="make")

    response = _preview(client, user, housing, 1)
    assert response.status_code == 200, response.text
    child = next(row for row in response.json()["work_orders"] if row["release_group"] == "WELD-SUB")
    by_part = {row["part_number"]: row for row in child["operations"]}
    assert set(by_part) == {by_routing.part_number, by_center.part_number}
    assert leaf.part_number not in by_part
    assert by_part[by_routing.part_number]["name"].endswith("Weld sub")
    assert by_part[by_center.part_number]["name"] == f"{by_center.part_number} - Centered sub"
    assert by_part[by_center.part_number]["work_center_id"] == center.id


def test_rev_j_weld_sub_preview_emits_eleven_subassembly_ops(client: TestClient, db_session: Session):
    user = _user(db_session)
    housing, center, subs, flats, leaves = _rev_j_weld_housing(db_session)
    assert len(leaves) == 34

    response = _preview(client, user, housing, 6)
    assert response.status_code == 200, response.text
    child = next(row for row in response.json()["work_orders"] if row["release_group"] == "WELD-SUB")
    part_numbers = [row["part_number"] for row in child["operations"]]
    assert len(part_numbers) == 11
    assert part_numbers == [sub.part_number for sub in subs] + [flat.part_number for flat in flats]
    assert not any(leaf.part_number in part_numbers for leaf in leaves)
    assert all(row["work_center_id"] == center.id for row in child["operations"])
    assert all(row["component_quantity"] == 6 for row in child["operations"])
    assert "no released routing and no work center" not in response.text


def test_repeated_subassembly_lines_share_one_explosion_decision(client: TestClient, db_session: Session):
    user = _user(db_session)
    center = _center(db_session)
    housing = _part(db_session, part_type="assembly", name="Housing")
    weld_sub = _part(db_session, part_type="assembly", name="Weld sub")
    leaf = _part(db_session, name="Unrouted leaf")
    _routing(db_session, housing, center, ["Fit Up"])
    bom = _bom(db_session, housing)
    _line(
        db_session,
        bom,
        weld_sub,
        item_number=10,
        quantity=1,
        release_mode="batch",
        release_group="WELD-SUB",
        work_center_id=center.id,
    )
    _line(db_session, bom, weld_sub, item_number=20, quantity=2, release_mode="batch", release_group="WELD-SUB")
    _line(db_session, _bom(db_session, weld_sub), leaf, item_number=10, item_type="make")

    refused = _preview(client, user, housing, 1)
    assert refused.status_code == 409, refused.text
    assert weld_sub.part_number in refused.json()["detail"]
    assert leaf.part_number not in refused.json()["detail"]

    response = _preview(client, user, housing, 1, group_work_centers={"WELD-SUB": center.id})
    assert response.status_code == 200, response.text
    child = next(row for row in response.json()["work_orders"] if row["release_group"] == "WELD-SUB")
    assert [row["part_number"] for row in child["operations"]] == [weld_sub.part_number]
    assert child["operations"][0]["component_quantity"] == 3
    assert child["operations"][0]["work_center_id"] == center.id
    assert leaf.part_number not in response.text
