"""Phase 2 nest assembly tag, worklist, browse filter, and parent link."""

import pytest
from fastapi import status
from sqlalchemy.orm import Session

from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart
from app.models.user import UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    Unit,
    api_token_headers,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    row,
)
from tests.api.test_laser_nest_standalone import _import_standalone_wo
from tests.api.test_laser_nest_units import _standalone_nest, _tag_nest

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def test_nest_unit_column_wins_over_parts_row(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    _tag_nest(db_session, nest, unit.part)
    other = Unit(db_session)
    nest.unit_part_id = other.part.id
    db_session.commit()

    detail = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin))
    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert detail.json()["nest_units"][0]["part_id"] == other.part.id


def test_office_can_set_and_clear_nest_unit(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)

    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert listed.status_code == status.HTTP_200_OK, listed.text
    assert nest.id in {row["laser_nest_id"] for row in listed.json()["items"]}

    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    assert tagged.json()["unit_part_id"] == unit.part.id
    db_session.refresh(nest)
    assert nest.unit_part_id == unit.part.id

    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert nest.id not in {row["laser_nest_id"] for row in listed.json()["items"]}

    cleared = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    db_session.refresh(nest)
    assert nest.unit_part_id is None


def test_api_token_cannot_set_nest_unit(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    refused = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=api_token_headers(client, admin),
        json={"unit_part_id": unit.part.id},
    )
    assert refused.status_code == status.HTTP_403_FORBIDDEN


def test_operator_cannot_set_nest_unit(client, db_session: Session):
    admin = make_user(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    refused = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(operator),
        json={"unit_part_id": unit.part.id},
    )
    assert refused.status_code == status.HTTP_403_FORBIDDEN


def test_browse_filters_and_groups_by_assembly(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    nest.unit_part_id = unit.part.id
    db_session.commit()

    filtered = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.part.id, "group": "assembly"},
    )
    assert filtered.status_code == status.HTTP_200_OK, filtered.text
    body = filtered.json()
    assert child["id"] in {row["id"] for row in body["items"]}
    assert unit.part.part_number in body["group_totals"]


def test_link_standalone_laser_wo_to_parent(client, db_session: Session):
    admin = make_user(db_session)
    parent = make_parent(db_session)
    work_center = make_laser_work_center(db_session, COMPANY_A)
    child = _import_standalone_wo(client, db_session, admin, work_center)

    linked = client.post(
        f"/api/v1/work-orders/{child['id']}/link-parent",
        headers=headers_for(admin),
        json={"parent_work_order_id": parent.id},
    )
    assert linked.status_code == status.HTTP_200_OK, linked.text
    assert linked.json()["parent_work_order_id"] == parent.id
    assert linked.json()["part_id"] is None


def test_office_clear_on_laser_child_stays_cleared(client, db_session: Session):
    admin = make_user(db_session)
    make_laser_work_center(db_session, COMPANY_A)
    parent = make_parent(db_session)
    imported = import_package(client, headers_for(admin), parent.id, rows=[row()])
    assert imported.status_code == status.HTTP_200_OK, imported.text
    child = (
        db_session.query(WorkOrder)
        .filter(WorkOrder.parent_work_order_id == parent.id, WorkOrder.company_id == COMPANY_A)
        .one()
    )
    nest = db_session.query(LaserNest).filter(LaserNest.company_id == COMPANY_A).order_by(LaserNest.id.desc()).first()
    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": parent.part_id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    cleared = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    db_session.refresh(nest)
    assert nest.unit_part_id is None
    assert nest.unit_assembly_cleared is True
    detail = client.get(f"/api/v1/work-orders/{child.id}", headers=headers_for(admin))
    nest_payloads = [op["laser_nest"] for op in detail.json()["operations"] if op.get("laser_nest")]
    assert nest_payloads
    assert all(payload["nest_units"] == [] for payload in nest_payloads)
    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert nest.id in {row["laser_nest_id"] for row in listed.json()["items"]}


def test_parts_edit_does_not_overwrite_office_tag(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    rows = db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).all()
    if not rows:
        _tag_nest(db_session, nest, unit.decoy)
        rows = db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).all()
    for row in rows:
        row.unit_part_id = unit.decoy.id
    db_session.commit()
    link = rows[0]
    picked = unit.components["7"][0][0]
    assigned = client.put(
        f"/api/v1/laser-nests/parts/{link.id}",
        headers=headers_for(admin),
        json={"version": link.version, "part_id": picked.id, "confirm": False},
    )
    assert assigned.status_code == status.HTTP_200_OK, assigned.text
    db_session.refresh(nest)
    assert nest.unit_part_id == unit.part.id


def test_classic_laser_child_cannot_be_unlinked(client, db_session: Session):
    admin = make_user(db_session)
    make_laser_work_center(db_session, COMPANY_A)
    parent = make_parent(db_session)
    imported = import_package(client, headers_for(admin), parent.id, rows=[row()])
    assert imported.status_code == status.HTTP_200_OK, imported.text
    child = (
        db_session.query(WorkOrder)
        .filter(WorkOrder.parent_work_order_id == parent.id, WorkOrder.company_id == COMPANY_A)
        .one()
    )
    refused = client.post(
        f"/api/v1/work-orders/{child.id}/link-parent",
        headers=headers_for(admin),
        json={"parent_work_order_id": None},
    )
    assert refused.status_code == status.HTTP_409_CONFLICT, refused.text
    db_session.refresh(child)
    assert child.parent_work_order_id == parent.id


def test_terminal_parent_cannot_receive_nest_link(client, db_session: Session):
    admin = make_user(db_session)
    parent = make_parent(db_session)
    parent.status = WorkOrderStatus.COMPLETE
    db_session.commit()
    work_center = make_laser_work_center(db_session, COMPANY_A)
    child = _import_standalone_wo(client, db_session, admin, work_center)
    refused = client.post(
        f"/api/v1/work-orders/{child['id']}/link-parent",
        headers=headers_for(admin),
        json={"parent_work_order_id": parent.id},
    )
    assert refused.status_code == status.HTTP_409_CONFLICT, refused.text


def test_parent_link_does_not_rewrite_mixed_parts_units(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    parent = make_parent(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    _tag_nest(db_session, nest, unit.part, row_index=1)
    _tag_nest(db_session, nest, unit.decoy, row_index=2)
    nest.unit_part_id = None
    db_session.commit()
    linked = client.post(
        f"/api/v1/work-orders/{_child['id']}/link-parent",
        headers=headers_for(admin),
        json={"parent_work_order_id": parent.id},
    )
    assert linked.status_code == status.HTTP_200_OK, linked.text
    rows = db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).all()
    assert {row.unit_part_id for row in rows} == {unit.part.id, unit.decoy.id}
    db_session.refresh(nest)
    assert nest.unit_part_id is None


def test_browse_filter_honors_office_tag_over_parts_row(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    _tag_nest(db_session, nest, unit.part)
    nest.unit_part_id = unit.decoy.id
    db_session.commit()
    decoy = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.decoy.id},
    )
    assert decoy.status_code == status.HTTP_200_OK, decoy.text
    assert child["id"] in {row["id"] for row in decoy.json()["items"]}
    parts_unit = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.part.id},
    )
    assert child["id"] not in {row["id"] for row in parts_unit.json()["items"]}


def test_browse_filter_honors_office_tag_over_laser_child_part(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    make_laser_work_center(db_session, COMPANY_A)
    parent = make_parent(db_session)
    imported = import_package(client, headers_for(admin), parent.id, rows=[row()])
    assert imported.status_code == status.HTTP_200_OK, imported.text
    child = (
        db_session.query(WorkOrder)
        .filter(WorkOrder.parent_work_order_id == parent.id, WorkOrder.company_id == COMPANY_A)
        .one()
    )
    nest = db_session.query(LaserNest).filter(LaserNest.company_id == COMPANY_A).order_by(LaserNest.id.desc()).first()
    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.decoy.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    parent_filter = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": parent.part_id},
    )
    assert parent_filter.status_code == status.HTTP_200_OK, parent_filter.text
    parent_ids = {row["id"] for row in parent_filter.json()["items"]}
    assert parent.id in parent_ids
    assert child.id not in parent_ids
    decoy_filter = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.decoy.id},
    )
    assert child.id in {row["id"] for row in decoy_filter.json()["items"]}


def test_browse_type_counts_honor_assembly_filter(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    nest.unit_part_id = unit.part.id
    db_session.commit()
    filtered = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.part.id},
    )
    assert filtered.status_code == status.HTTP_200_OK, filtered.text
    body = filtered.json()
    assert body["type_counts"]["laser_cutting"] == 1
    assert body["type_counts"]["production"] == 0
    assert child["id"] in {row["id"] for row in body["items"]}
