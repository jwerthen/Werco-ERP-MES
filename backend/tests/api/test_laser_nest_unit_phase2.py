"""Phase 2 nest assembly tag, worklist, browse filter, and parent link."""

import io

import pytest
from fastapi import status
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_NEST_PARENT_LINK
from app.models.audit_log import AuditLog
from app.models.bom import BOMItem
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.laser_nest_part import LaserNestPart
from app.models.part import Part
from app.models.user import UserRole
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.laser_nest_unit_service import UNIT_IS_SUB_ASSEMBLY_DETAIL
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    Unit,
    _next,
    _part,
    api_token_headers,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    row,
)
from tests.api.test_laser_nest_standalone import _cnc_zip, _import_standalone_wo, _standalone_import, _wo_import
from tests.api.test_laser_nest_units import _standalone_nest, _tag_nest

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _listed_nest_ids(payload: dict) -> set:
    ids = set()
    for row in payload["items"]:
        ids.add(row["laser_nest_id"])
        ids.update(program["laser_nest_id"] for program in row.get("programs") or [])
    return ids


def _live_nests_on_wo(db: Session, work_order_id: int) -> list:
    return (
        db.query(LaserNest)
        .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
        .filter(
            WorkOrderOperation.work_order_id == work_order_id,
            LaserNest.company_id == COMPANY_A,
            LaserNest.is_deleted.is_(False),
        )
        .order_by(LaserNest.id)
        .all()
    )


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
    assert nest.id in _listed_nest_ids(listed.json())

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
    assert nest.id not in _listed_nest_ids(listed.json())

    cleared = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    db_session.refresh(nest)
    assert nest.unit_part_id is None


def test_office_cannot_tag_a_sub_assembly(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    sub = _part(db_session, "ZZ-SUB-ASM", part_type="assembly")
    db_session.add(
        BOMItem(
            bom_id=unit.bom.id,
            component_part_id=sub.id,
            item_number=90,
            quantity=1,
            item_type="make",
            line_type="component",
            company_id=COMPANY_A,
        )
    )
    db_session.commit()

    refused = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": sub.id},
    )
    assert refused.status_code == status.HTTP_400_BAD_REQUEST, refused.text
    assert refused.json()["detail"] == UNIT_IS_SUB_ASSEMBLY_DETAIL
    db_session.refresh(nest)
    assert nest.unit_part_id is None

    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text

    nest.unit_part_id = sub.id
    db_session.commit()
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
    assert nest.id in _listed_nest_ids(listed.json())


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


def test_browse_cleared_laser_child_does_not_match_parent_assembly(client, db_session: Session):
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
    parent_part = db_session.query(Part).filter(Part.id == parent.part_id).one()

    before = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": parent.part_id},
    )
    assert before.status_code == status.HTTP_200_OK, before.text
    assert child.id in {row["id"] for row in before.json()["items"]}

    cleared = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text

    filtered = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": parent.part_id},
    )
    assert filtered.status_code == status.HTTP_200_OK, filtered.text
    filtered_ids = {row["id"] for row in filtered.json()["items"]}
    assert parent.id in filtered_ids
    assert child.id not in filtered_ids

    grouped = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"group": "assembly", "work_order_type": "laser_cutting"},
    )
    assert grouped.status_code == status.HTTP_200_OK, grouped.text
    grouped_body = grouped.json()
    child_row = next(row for row in grouped_body["items"] if row["id"] == child.id)
    assert child_row["nest_units"] == []
    assert "No assembly" in grouped_body["group_totals"]
    assert parent_part.part_number not in grouped_body["group_totals"]


def test_browse_cleared_standalone_search_does_not_use_parent_fallback(client, db_session: Session):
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
    child_nests = (
        db_session.query(LaserNest)
        .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
        .filter(
            WorkOrderOperation.work_order_id == child["id"],
            LaserNest.company_id == COMPANY_A,
            LaserNest.is_deleted.is_(False),
        )
        .all()
    )
    assert child_nests
    for nest in child_nests:
        cleared = client.post(
            f"/api/v1/laser-nests/{nest.id}/unit",
            headers=headers_for(admin),
            json={"unit_part_id": None},
        )
        assert cleared.status_code == status.HTTP_200_OK, cleared.text

    parent_part = db_session.query(Part).filter(Part.id == parent.part_id).one()
    searched = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"search": parent_part.part_number, "work_order_type": "laser_cutting"},
    )
    assert searched.status_code == status.HTTP_200_OK, searched.text
    assert child["id"] not in {row["id"] for row in searched.json()["items"]}


def test_browse_customers_honor_assembly_filter(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child_a, nest_a = _standalone_nest(client, db_session, admin)
    child_b, nest_b = _standalone_nest(client, db_session, admin)
    wo_a = db_session.query(WorkOrder).filter(WorkOrder.id == child_a["id"]).one()
    wo_b = db_session.query(WorkOrder).filter(WorkOrder.id == child_b["id"]).one()
    wo_a.customer_name = "Acme"
    wo_b.customer_name = "Beta"
    nest_a.unit_part_id = unit.part.id
    nest_b.unit_part_id = unit.decoy.id
    db_session.commit()

    filtered = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.part.id},
    )
    assert filtered.status_code == status.HTTP_200_OK, filtered.text
    body = filtered.json()
    assert child_a["id"] in {row["id"] for row in body["items"]}
    assert child_b["id"] not in {row["id"] for row in body["items"]}
    assert body["customers"] == ["Acme"]


def test_api_token_cannot_standalone_import_with_parent(client, db_session: Session):
    admin = make_user(db_session)
    parent = make_parent(db_session)
    work_center = make_laser_work_center(db_session, COMPANY_A)
    refused = client.post(
        "/api/v1/work-orders/laser-nest-packages/standalone/import",
        headers=api_token_headers(client, admin),
        data={
            "work_center_id": str(work_center.id),
            "release": "true",
            "parent_work_order_id": str(parent.id),
        },
        files={"file": ("nests.zip", io.BytesIO(_cnc_zip("NEST-A_QTY1.nc")), "application/zip")},
    )
    assert refused.status_code == status.HTTP_403_FORBIDDEN, refused.text
    assert refused.json()["detail"] == API_TOKEN_NEST_PARENT_LINK
    assert (
        db_session.query(WorkOrder)
        .filter(WorkOrder.parent_work_order_id == parent.id, WorkOrder.company_id == COMPANY_A)
        .count()
        == 0
    )

    allowed = _standalone_import(
        client,
        api_token_headers(client, admin),
        _cnc_zip("NEST-B_QTY1.nc"),
        work_center_id=work_center.id,
    )
    assert allowed.status_code == status.HTTP_200_OK, allowed.text
    assert allowed.json()["child_work_order"]["parent_work_order_id"] is None


def test_no_assembly_worklist_groups_by_laser_work_order(client, db_session: Session):
    admin = make_user(db_session)
    work_center = make_laser_work_center(db_session, COMPANY_A)
    first = _import_standalone_wo(client, db_session, admin, work_center)
    second = _import_standalone_wo(client, db_session, admin, work_center)

    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert listed.status_code == status.HTTP_200_OK, listed.text
    body = listed.json()
    jobs = {row["work_order_id"]: row for row in body["items"]}
    assert first["id"] in jobs and second["id"] in jobs
    assert body["total"] == len(body["items"])
    first_row = jobs[first["id"]]
    first_nests = _live_nests_on_wo(db_session, first["id"])
    assert first_row["nest_count"] == len(first_nests) >= 2
    assert first_row["untagged_count"] == first_row["nest_count"]
    assert first_row["total_planned_runs"] == sum(nest.planned_runs for nest in first_nests)
    assert {program["laser_nest_id"] for program in first_row["programs"]} == {nest.id for nest in first_nests}
    assert first_row["sheet_summary"]


def test_set_unit_tags_every_live_nest_on_the_laser_work_order(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    siblings = _live_nests_on_wo(db_session, child["id"])
    assert len(siblings) >= 2

    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    db_session.expire_all()
    siblings = _live_nests_on_wo(db_session, child["id"])
    assert {row.unit_part_id for row in siblings} == {unit.part.id}
    assert all(row.unit_assembly_cleared is False for row in siblings)
    package = (
        db_session.query(LaserNestPackage)
        .filter(LaserNestPackage.child_work_order_id == child["id"], LaserNestPackage.company_id == COMPANY_A)
        .one()
    )
    assert package.unit_part_id == unit.part.id
    detail = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin))
    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert detail.json()["nest_units"][0]["part_id"] == unit.part.id
    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert child["id"] not in {row["work_order_id"] for row in listed.json()["items"]}
    audits = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "laser_nest", AuditLog.resource_id.in_([row.id for row in siblings]))
        .all()
    )
    tagged_ids = {
        row.resource_id
        for row in audits
        if (row.extra_data or {}).get("source") == "nest_unit"
        and (row.extra_data or {}).get("scope") == "laser_work_order"
    }
    assert tagged_ids == {row.id for row in siblings}


def test_changing_the_assembly_retags_every_live_nest_on_the_laser_work_order(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    changed = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.decoy.id},
    )
    assert changed.status_code == status.HTTP_200_OK, changed.text
    db_session.expire_all()
    siblings = _live_nests_on_wo(db_session, child["id"])
    assert {row.unit_part_id for row in siblings} == {unit.decoy.id}
    package = (
        db_session.query(LaserNestPackage)
        .filter(LaserNestPackage.child_work_order_id == child["id"], LaserNestPackage.company_id == COMPANY_A)
        .one()
    )
    assert package.unit_part_id == unit.decoy.id
    detail = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin))
    assert detail.json()["nest_units"][0]["part_id"] == unit.decoy.id
    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert child["id"] not in {row["work_order_id"] for row in listed.json()["items"]}


def test_clear_unit_clears_every_live_nest_on_the_laser_work_order(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    cleared = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    db_session.expire_all()
    siblings = _live_nests_on_wo(db_session, child["id"])
    assert all(row.unit_part_id is None and row.unit_assembly_cleared is True for row in siblings)
    package = (
        db_session.query(LaserNestPackage)
        .filter(LaserNestPackage.child_work_order_id == child["id"], LaserNestPackage.company_id == COMPANY_A)
        .one()
    )
    assert package.unit_part_id is None
    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    jobs = [row for row in listed.json()["items"] if row["work_order_id"] == child["id"]]
    assert len(jobs) == 1
    assert jobs[0]["untagged_count"] == len(siblings)


def test_classic_laser_child_clear_stays_cleared_for_every_nest(client, db_session: Session):
    admin = make_user(db_session)
    work_center = make_laser_work_center(db_session, COMPANY_A)
    parent = make_parent(db_session)
    imported = _wo_import(
        client,
        headers_for(admin),
        parent.id,
        _cnc_zip("NEST-A_QTY1.nc", "NEST-B_QTY2.nc"),
        work_center_id=work_center.id,
    )
    assert imported.status_code == status.HTTP_200_OK, imported.text
    child = (
        db_session.query(WorkOrder)
        .filter(WorkOrder.parent_work_order_id == parent.id, WorkOrder.company_id == COMPANY_A)
        .one()
    )
    nests = _live_nests_on_wo(db_session, child.id)
    assert len(nests) >= 2
    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert child.id not in {row["work_order_id"] for row in listed.json()["items"]}

    cleared = client.post(
        f"/api/v1/laser-nests/{nests[0].id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    db_session.expire_all()
    nests = _live_nests_on_wo(db_session, child.id)
    assert all(nest.unit_part_id is None and nest.unit_assembly_cleared is True for nest in nests)
    db_session.refresh(child)
    assert child.parent_work_order_id == parent.id
    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    jobs = [row for row in listed.json()["items"] if row["work_order_id"] == child.id]
    assert len(jobs) == 1
    assert jobs[0]["parent_work_order_id"] == parent.id
    detail = client.get(f"/api/v1/work-orders/{child.id}", headers=headers_for(admin))
    nest_payloads = [op["laser_nest"] for op in detail.json()["operations"] if op.get("laser_nest")]
    assert nest_payloads
    assert all(payload["nest_units"] == [] for payload in nest_payloads)


def _assembly_parent(
    db: Session,
    *,
    wo_status: WorkOrderStatus,
    part_number: str,
    part_name: str,
    customer_name: str,
    customer_po: str = None,
    company_id: int = COMPANY_A,
) -> WorkOrder:
    part = _part(db, part_number, company_id=company_id, part_type="assembly")
    part.part_number = part_number
    part.name = part_name
    work_order = WorkOrder(
        work_order_number=f"WO-{part_number}-{_next()}",
        part_id=part.id,
        quantity_ordered=1,
        status=wo_status,
        priority=3,
        customer_name=customer_name,
        customer_po=customer_po,
        company_id=company_id,
        work_order_type="production",
    )
    db.add(work_order)
    db.commit()
    db.refresh(work_order)
    return work_order


def test_eligible_laser_parent_list_matches_link_rules(client, db_session: Session):
    admin = make_user(db_session)
    work_center = make_laser_work_center(db_session, COMPANY_A)
    child = _import_standalone_wo(client, db_session, admin, work_center)

    draft = _assembly_parent(
        db_session,
        wo_status=WorkOrderStatus.DRAFT,
        part_number="M3-80S-70S-30PF-J",
        part_name="M3-80S-70S-30PF-J-HSG",
        customer_name="Miratech",
        customer_po="PO-MIRA-4412",
    )
    draft.work_order_number = "WO-20261208-082"
    db_session.commit()
    released = _assembly_parent(
        db_session,
        wo_status=WorkOrderStatus.RELEASED,
        part_number="ASM-REL",
        part_name="Released housing",
        customer_name="Miratech",
    )
    in_progress = _assembly_parent(
        db_session,
        wo_status=WorkOrderStatus.IN_PROGRESS,
        part_number="ASM-IP",
        part_name="In progress housing",
        customer_name="Acme",
    )
    on_hold = _assembly_parent(
        db_session,
        wo_status=WorkOrderStatus.ON_HOLD,
        part_number="ASM-HOLD",
        part_name="Held housing",
        customer_name="Acme",
    )
    complete = _assembly_parent(
        db_session,
        wo_status=WorkOrderStatus.COMPLETE,
        part_number="ASM-DONE",
        part_name="Finished housing",
        customer_name="Acme",
    )
    occupied = make_parent(db_session)
    other_laser = WorkOrder(
        work_order_number=f"WO-LASER-{_next()}",
        part_id=None,
        parent_work_order_id=occupied.id,
        work_order_type="laser_cutting",
        quantity_ordered=1,
        status=WorkOrderStatus.RELEASED,
        priority=3,
        company_id=COMPANY_A,
    )
    db_session.add(other_laser)
    db_session.commit()

    listed = client.get(
        "/api/v1/work-orders/",
        headers=headers_for(admin),
        params={"eligible_laser_parent_for": child["id"], "limit": 5000},
    )
    assert listed.status_code == status.HTTP_200_OK, listed.text
    ids = {row["id"] for row in listed.json()}
    assert {draft.id, released.id, in_progress.id, on_hold.id} <= ids
    assert complete.id not in ids
    assert occupied.id not in ids
    assert child["id"] not in ids
    housing = next(row for row in listed.json() if row["id"] == draft.id)
    assert housing["work_order_number"] == "WO-20261208-082"
    assert housing["part_number"] == "M3-80S-70S-30PF-J"
    assert housing["part_name"] == "M3-80S-70S-30PF-J-HSG"
    assert housing["part_type"] == "assembly"
    assert housing["customer_name"] == "Miratech"
    assert housing["customer_po"] == "PO-MIRA-4412"

    searched = client.get(
        "/api/v1/work-orders/",
        headers=headers_for(admin),
        params={"eligible_laser_parent_for": child["id"], "search": "Miratech", "limit": 5000},
    )
    assert searched.status_code == status.HTTP_200_OK, searched.text
    searched_ids = {row["id"] for row in searched.json()}
    assert draft.id in searched_ids
    assert in_progress.id not in searched_ids

    missing = client.get(
        "/api/v1/work-orders/",
        headers=headers_for(admin),
        params={"eligible_laser_parent_for": 999999, "limit": 10},
    )
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text


def test_eligible_laser_parent_list_keeps_the_current_parent(client, db_session: Session):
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

    listed = client.get(
        "/api/v1/work-orders/",
        headers=headers_for(admin),
        params={"eligible_laser_parent_for": child["id"], "limit": 5000},
    )
    assert listed.status_code == status.HTTP_200_OK, listed.text
    assert parent.id in {row["id"] for row in listed.json()}
