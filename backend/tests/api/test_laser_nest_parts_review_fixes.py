"""PR 6a review fixes: guards and records around laser nest part links (migration 143).

Fictitious data only (ZZ-100-TEST-A family, CNC 99001).
"""

import pytest
from fastapi import HTTPException, status
from pydantic import ValidationError

from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.schemas.laser_nest_part import NestPartsMatchRequest
from app.services.laser_nest_parts_service import (
    PART_GONE_SINCE_PLAN_DETAIL,
    PlannedNestPart,
    PlannedNestParts,
    assert_confirmed_parts_still_live,
)
from app.services.laser_nest_parts_table import NestPartRow
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    Unit,
    _part,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    row,
)


def _import_confirming(client, db_session, part_id):
    admin = make_user(db_session)
    Unit(db_session)
    make_laser_work_center(db_session)
    parent = make_parent(db_session)
    resp = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": part_id, "confirm": True}])],
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    return admin, parent


# --------------------------------------------------------------------------- #
# Part hard delete refuses a part a nest link or its ledger names
# --------------------------------------------------------------------------- #
class TestPartHardDeleteGuard:
    def test_parts_door_refuses_a_part_a_confirmed_nest_link_names(self, client, db_session):
        loose = _part(db_session, "ZZ-200-TEST-B")
        db_session.commit()
        admin, _parent = _import_confirming(client, db_session, loose.id)
        assert db_session.query(LaserNestPart).filter_by(part_id=loose.id, status="confirmed").count() == 1

        resp = client.delete(f"/api/v1/parts/{loose.id}?hard_delete=true", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, resp.text
        assert "laser nest part ledger" in resp.json()["detail"]
        db_session.expire_all()
        assert db_session.get(type(loose), loose.id) is not None

    def test_materials_door_refuses_too(self, client, db_session):
        sheet = _part(db_session, "ZZ-300-TEST-C", part_type="raw_material")
        db_session.commit()
        admin, _parent = _import_confirming(client, db_session, sheet.id)

        resp = client.delete(f"/api/v1/materials/{sheet.id}?hard_delete=true", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, resp.text
        assert "laser nest" in resp.json()["detail"]

    def test_a_proposed_only_link_still_refuses(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        assert db_session.query(LaserNestPartRecord).count() == 0
        # The unit is named by every proposed row; its own BOM keeps the earlier guard from firing
        # first, so drive the history helper directly.
        from app.services.part_revision_service import hard_delete_history_refusal

        refusal = hard_delete_history_refusal(db_session, COMPANY_A, unit.part.id, "Part")
        assert refusal is not None and "parts-table" in refusal


# --------------------------------------------------------------------------- #
# Work order hard delete removes the live rows after ledgering them
# --------------------------------------------------------------------------- #
def test_hard_deleting_the_job_removes_live_links_and_counts_them_on_the_audit_row(client, db_session):
    admin = make_user(db_session)
    real_unit = Unit(db_session)
    make_laser_work_center(db_session)
    parent = make_parent(db_session)
    resp = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": real_unit.part_for("7").id, "confirm": True}])],
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
    nest_id = db_session.query(LaserNest).one().id
    laser.status = WorkOrderStatus.CANCELLED
    db_session.commit()

    resp = client.delete(f"/api/v1/work-orders/{laser.id}?hard_delete=true", headers=headers_for(admin))
    assert resp.status_code == status.HTTP_204_NO_CONTENT, resp.text
    db_session.expire_all()
    assert db_session.query(LaserNestPart).filter_by(laser_nest_id=nest_id).count() == 0
    assert db_session.query(LaserNestPartRecord).filter_by(event="work_order_deleted").count() == 1
    row_ = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "work_order", AuditLog.resource_id == laser.id, AuditLog.action == "DELETE")
        .one()
    )
    assert row_.extra_data["nest_part_rows_removed"] == 3
    assert row_.extra_data["nest_part_links_recorded"] == 1
    assert row_.extra_data["nest_part_link_part_ids"] == [real_unit.part_for("7").id]


def test_a_reimport_counts_superseded_links_on_its_work_order_audit_row(client, db_session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    make_laser_work_center(db_session)
    parent = make_parent(db_session)
    first = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
    )
    assert first.status_code == status.HTTP_200_OK, first.text
    laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
    second = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
    assert second.status_code == status.HTTP_200_OK, second.text
    db_session.expire_all()
    superseded = db_session.query(LaserNestPartRecord).filter_by(event="superseded_by_import").one()
    deletes = (
        db_session.query(AuditLog)
        .filter(
            AuditLog.resource_type == "laser_nest",
            AuditLog.resource_id == superseded.laser_nest_id,
            AuditLog.action == "DELETE",
        )
        .all()
    )
    assert len(deletes) == 1
    assert deletes[0].extra_data["nest_part_links_superseded"] == 1
    assert deletes[0].extra_data["nest_part_link_part_ids"] == [unit.part_for("7").id]
    assert laser.id == deletes[0].extra_data["child_work_order_id"]


# --------------------------------------------------------------------------- #
# Carry: a builder who cannot open the PDF never becomes the recorded confirmer
# --------------------------------------------------------------------------- #
def test_a_builder_who_cannot_open_the_nest_pdf_gets_proposals_not_confirmations(client, db_session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    make_laser_work_center(db_session)
    parent = make_parent(db_session)
    resp = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
    nest = db_session.query(LaserNest).one()
    document = db_session.get(Document, nest.document_id)
    document.access_level = "export_controlled"  # the admin carries no export authorization
    db_session.commit()

    resp = client.post(
        f"/api/v1/work-orders/{laser.id}/duplicate", json={"quantity_ordered": 3}, headers=headers_for(admin)
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    changes = resp.json()["nest_part_changes"]
    assert [(c["row_index"], c["status"], c["reason"]) for c in changes] == [(1, "proposed", "pdf_not_visible")]
    new_nest = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first()
    carried = db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest.id, row_index=1).one()
    assert (carried.status, carried.confirmed_by) == ("proposed", None)
    assert db_session.query(LaserNestPartRecord).filter_by(laser_nest_id=new_nest.id).count() == 0


def test_a_carried_confirmation_keeps_the_original_confirmer_on_its_audit_row(client, db_session):
    admin = make_user(db_session)
    builder = make_user(db_session)
    unit = Unit(db_session)
    make_laser_work_center(db_session)
    parent = make_parent(db_session)
    resp = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()

    resp = client.post(
        f"/api/v1/work-orders/{laser.id}/duplicate", json={"quantity_ordered": 3}, headers=headers_for(builder)
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    assert resp.json()["nest_part_changes"] == []
    new_nest = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first()
    carried = db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest.id, row_index=1).one()
    assert carried.confirmed_by == builder.id
    audit_row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "laser_nest_parts", AuditLog.resource_id == new_nest.id)
        .one()
    )
    provenance = audit_row.extra_data["carried_confirmations"]
    assert [(p["row_index"], p["source_confirmed_by"]) for p in provenance] == [(1, admin.id)]
    assert provenance[0]["source_confirmed_at"]


# --------------------------------------------------------------------------- #
# Import: a confirmed part soft-deleted after planning
# --------------------------------------------------------------------------- #
def test_a_confirmation_whose_part_was_deleted_since_planning_is_refused(db_session):
    part = _part(db_session, "ZZ-400-TEST-D")
    parse_row = NestPartRow(
        row_index=1,
        label_no=1,
        reference_raw="ZZ-400-TEST-D_ITEM 1_ZZ PLATE",
        find_number="1",
        flags=(),
        description="ZZ PLATE",
        stated_qty_per_unit=None,
        sheet_qty=1,
        total_qty=1,
        missing_qty=0,
        weight_raw="",
        dim_x_raw="",
        dim_y_raw="",
        qty_per_run=None,
    )
    plan = PlannedNestParts(
        rows=[
            PlannedNestPart(
                row=parse_row,
                unit_part_id=None,
                part_id=part.id,
                bom_item_id=None,
                match_source="manual",
                status="confirmed",
            )
        ],
        runs=1,
        unit_part_id=None,
        units=None,
    )
    assert_confirmed_parts_still_live(db_session, plan, company_id=COMPANY_A)  # live: no raise
    part.is_deleted = True
    db_session.flush()
    with pytest.raises(HTTPException) as caught:
        assert_confirmed_parts_still_live(db_session, plan, company_id=COMPANY_A)
    assert caught.value.status_code == 409 and caught.value.detail == PART_GONE_SINCE_PLAN_DETAIL
    # Another company's id is never "live" here either.
    plan.rows[0].part_id = part.id
    with pytest.raises(HTTPException):
        assert_confirmed_parts_still_live(db_session, plan, company_id=COMPANY_A + 99)


# --------------------------------------------------------------------------- #
# Match request: duplicate keys / row indexes are 422, never a silent overwrite
# --------------------------------------------------------------------------- #
class TestMatchRequestValidation:
    def test_duplicate_nest_keys_are_refused(self):
        with pytest.raises(ValidationError):
            NestPartsMatchRequest.model_validate({"nests": [{"key": "a", "rows": []}, {"key": "a", "rows": []}]})

    def test_duplicate_row_indexes_are_refused(self):
        line = {"row_index": 1, "reference_raw": "TEST-A_ITEM 7_ZZ PLATE"}
        with pytest.raises(ValidationError):
            NestPartsMatchRequest.model_validate({"nests": [{"key": "a", "rows": [line, line]}]})

    def test_the_endpoint_answers_422(self, client, db_session):
        admin = make_user(db_session)
        resp = client.post(
            "/api/v1/laser-nests/parts/match",
            headers=headers_for(admin),
            json={"nests": [{"key": "a", "rows": []}, {"key": "a", "rows": []}]},
        )
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
