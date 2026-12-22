"""Derived nest_units on work-order and shop-floor reads.

Resolution: laser_nests.unit_part_id when set (migration 155); else distinct
unit_part_id on live nests' parts rows; else a laser child's parent / own part;
else []. Reads never parse a PDF. Browse is batched.
"""

import pytest
from fastapi import status
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart
from app.models.part import Part
from app.models.work_order import WorkOrder
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    Unit,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    row,
)
from tests.api.test_laser_nest_standalone import _import_standalone_wo

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

BROWSE = "/api/v1/work-orders/browse"
LIST = "/api/v1/work-orders/"


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def _tag_nest(db: Session, nest: LaserNest, unit: Part, *, row_index: int = 1) -> None:
    db.add(
        LaserNestPart(
            company_id=nest.company_id,
            laser_nest_id=nest.id,
            row_index=row_index,
            unit_part_id=unit.id,
            reference_raw="TEST UNIT TAG",
            match_source="backfill",
            status="unmatched",
            find_flags=[],
        )
    )
    db.commit()


def _standalone_nest(client, db: Session, admin) -> tuple[dict, LaserNest]:
    work_center = make_laser_work_center(db, COMPANY_A)
    child = _import_standalone_wo(client, db, admin, work_center)
    nest = db.query(LaserNest).filter(LaserNest.company_id == COMPANY_A).order_by(LaserNest.id.desc()).first()
    assert nest is not None
    return child, nest


class TestNestUnitsResolution:
    def test_single_unit_on_a_standalone_nest(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        child, nest = _standalone_nest(client, db_session, admin)
        _tag_nest(db_session, nest, unit.part)

        detail = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin))
        assert detail.status_code == status.HTTP_200_OK, detail.text
        body = detail.json()
        assert body["part_id"] is None
        assert body["nest_units"] == [
            {
                "part_id": unit.part.id,
                "part_number": unit.part.part_number,
                "part_name": unit.part.name,
                "drawing_number": unit.part.drawing_number,
            }
        ]
        nest_payload = next(
            op["laser_nest"] for op in body["operations"] if op.get("laser_nest") and op["laser_nest"]["id"] == nest.id
        )
        assert nest_payload["nest_units"][0]["part_id"] == unit.part.id

        listed = client.get(LIST, headers=headers_for(admin), params={"all_statuses": True}).json()
        row = next(item for item in listed if item["id"] == child["id"])
        assert row["nest_units"][0]["part_number"] == unit.part.part_number

        work_order = db_session.query(WorkOrder).filter(WorkOrder.id == child["id"]).one()
        work_order.customer_name = "Acme"
        work_order.customer_po = "PO-NEST"
        db_session.commit()
        dashboard = client.get(
            "/api/v1/work-orders/customer-po-dashboard",
            headers=headers_for(admin),
            params={"customer_name": "Acme", "customer_po": "PO-NEST"},
        )
        assert dashboard.status_code == status.HTTP_200_OK, dashboard.text
        po_row = next(item for item in dashboard.json()["items"] if item["id"] == child["id"])
        assert po_row["nest_units"][0]["part_id"] == unit.part.id

        browsed = client.get(BROWSE, headers=headers_for(admin), params={"work_order_type": "laser_cutting"}).json()
        item = next(entry for entry in browsed["items"] if entry["id"] == child["id"])
        assert item["nest_units"][0]["part_id"] == unit.part.id

    def test_multi_unit_is_deduped_and_ordered_by_part_number(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        child, nest = _standalone_nest(client, db_session, admin)
        _tag_nest(db_session, nest, unit.decoy, row_index=1)
        _tag_nest(db_session, nest, unit.part, row_index=2)
        _tag_nest(db_session, nest, unit.part, row_index=3)

        body = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin)).json()
        numbers = [entry["part_number"] for entry in body["nest_units"]]
        assert numbers == sorted(numbers, key=str.lower)
        assert {entry["part_id"] for entry in body["nest_units"]} == {unit.part.id, unit.decoy.id}

    def test_laser_child_falls_back_to_the_parent_part(self, client, db_session):
        admin = make_user(db_session)
        make_laser_work_center(db_session, COMPANY_A)
        parent = make_parent(db_session, COMPANY_A)
        resp = import_package(client, headers_for(admin), parent.id, rows=[row()])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        child = (
            db_session.query(WorkOrder)
            .filter(WorkOrder.parent_work_order_id == parent.id, WorkOrder.company_id == COMPANY_A)
            .one()
        )
        body = client.get(f"/api/v1/work-orders/{child.id}", headers=headers_for(admin)).json()
        parent_part = db_session.query(Part).filter(Part.id == parent.part_id).one()
        assert body["part_number"] == parent_part.part_number
        assert body["part_name"] == parent_part.name
        assert body["nest_units"][0]["part_id"] == parent.part_id

    def test_standalone_with_no_unit_is_empty(self, client, db_session):
        admin = make_user(db_session)
        child, _nest = _standalone_nest(client, db_session, admin)
        body = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin)).json()
        assert body["nest_units"] == []
        nest_payloads = [op["laser_nest"] for op in body["operations"] if op.get("laser_nest")]
        assert nest_payloads
        assert all(payload["nest_units"] == [] for payload in nest_payloads)

    def test_browse_batches_nest_units(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        first, nest_a = _standalone_nest(client, db_session, admin)
        second, nest_b = _standalone_nest(client, db_session, admin)
        _tag_nest(db_session, nest_a, unit.part)
        _tag_nest(db_session, nest_b, unit.decoy)

        statements = []

        def capture(_conn, _cursor, statement, *_):
            statements.append(statement)

        event.listen(db_session.bind, "before_cursor_execute", capture)
        try:
            resp = client.get(
                BROWSE, headers=headers_for(admin), params={"work_order_type": "laser_cutting", "limit": 50}
            )
        finally:
            event.remove(db_session.bind, "before_cursor_execute", capture)
        assert resp.status_code == status.HTTP_200_OK, resp.text
        items = {item["id"]: item for item in resp.json()["items"]}
        assert items[first["id"]]["nest_units"][0]["part_id"] == unit.part.id
        assert items[second["id"]]["nest_units"][0]["part_id"] == unit.decoy.id
        nest_part_reads = [s for s in statements if "laser_nest_parts" in s.lower()]
        assert len(nest_part_reads) <= 2

    def test_shop_floor_nest_payload_carries_nest_units(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        child, nest = _standalone_nest(client, db_session, admin)
        _tag_nest(db_session, nest, unit.part)
        work_order = db_session.query(WorkOrder).filter(WorkOrder.id == child["id"]).one()
        operation = work_order.operations[0]
        assert operation.work_center_id is not None
        queue = client.get(
            f"/api/v1/shop-floor/work-center-queue/{operation.work_center_id}",
            headers=headers_for(admin),
        )
        assert queue.status_code == status.HTTP_200_OK, queue.text
        match = next(
            (
                row
                for row in queue.json()["queue"]
                if row.get("work_order_id") == child["id"] and (row.get("laser_nest") or {}).get("id") == nest.id
            ),
            None,
        )
        assert match is not None, queue.text
        assert match["laser_nest"]["nest_units"][0]["part_id"] == unit.part.id
