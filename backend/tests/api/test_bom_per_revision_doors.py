"""PR 7a (D18), second sweep: every create door pins, and every "which BOM of this part" probe
reads the ACTIVE revision once a part holds a BOM per revision (migration 144).

``test_bom_per_revision_pin.py`` covers the resolver, the main create door, duplicate, the
readers, uniqueness, restore and where-used/setup. This file covers what it leaves open:

* the remaining create doors -- quote conversion, the open-WO migration import, the MRP supply
  draft, the laser child, and template use (incl. a pre-144 stored snapshot with no ``bom_id``);
* the restore commit race (409, nothing saved);
* where-used with NO active revision (the newest, once);
* the Unit Setup reconcile / import probes and the change-log workbook reads;
* ``material_readiness`` no longer reading an unpinned, inactive revision.

"Rev 1 activated" is staged in the database the way PR 7b's verb will (old off, flush, new on).
Every probe test puts the INACTIVE revision at the LOWER id, so an unordered ``.first()`` -- the
pre-144 code -- would return the wrong row and the test would fail.

Fictitious data only: ZZ-100-TEST-A (rev 0 / rev 1), ZZ-200-TEST-B, ZZ-201-TEST-C.
"""

from datetime import date, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.api.endpoints.work_orders import _ensure_laser_child_work_order
from app.models.audit_log import AuditLog
from app.models.bom import BOM
from app.models.routing import Routing, RoutingOperation
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.models.work_order_template import WorkOrderTemplate
from app.services.audit_service import AuditService
from app.services.bom_import_service import _existing_bom_for_reconcile, _reject_existing_bom
from app.services.import_service import ParsedTable
from app.services.material_readiness_service import material_readiness
from app.services.migration_import_service import import_open_work_orders
from app.services.part_change_export_service import load_change_log_sheet
from app.services.part_change_import_service import _live_bom
from tests.api.test_bom_per_revision_pin import QTY, _activate_rev1, _bom, _job, _part
from tests.api.test_quote_conversion_ux import make_quote, mark_sent

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

TEMPLATES = "/api/v1/work-order-templates"


@pytest.fixture
def world(db_session: Session):
    """The same world as ``test_bom_per_revision_pin``: ZZ-100-TEST-A with an active, released rev 0."""
    db = db_session
    assembly = _part(db, "ZZ-100-TEST-A", "assembly")
    b = _part(db, "ZZ-200-TEST-B", "purchased", cost=2.0)
    c = _part(db, "ZZ-201-TEST-C", "purchased", cost=3.0)
    rev0 = _bom(db, assembly, "0", [(b, 2.0)])
    center = WorkCenter(name="ZZ Assembly", code="ZZ-ASM", work_center_type="assembly", is_active=True, company_id=1)
    db.add(center)
    db.commit()
    return {"assembly": assembly, "b": b, "c": c, "rev0": rev0, "center": center}


def _route(db: Session, part, center) -> None:
    routing = Routing(part_id=part.id, revision="A", status="released", is_active=True, company_id=part.company_id)
    db.add(routing)
    db.flush()
    db.add(
        RoutingOperation(
            routing_id=routing.id,
            sequence=10,
            operation_number="10",
            name="ZZ Assemble",
            work_center_id=center.id,
            run_hours_per_unit=0.1,
            is_active=True,
            company_id=part.company_id,
        )
    )
    db.commit()


# --------------------------------------------------------------------------- create doors


def test_quote_conversion_pins_the_bom_active_at_conversion(client, db_session, admin_headers, world):
    rev1 = _activate_rev1(db_session, world)  # rev 0 (lower id) inactive: "active", not "first"
    quote = make_quote(db_session, client, admin_headers, [world["assembly"].id], [QTY])
    mark_sent(client, admin_headers, quote)

    response = client.post(
        f"/api/v1/quotes/{quote['id']}/convert", headers=admin_headers, json={"line_ids": [quote["lines"][0]["id"]]}
    )
    assert response.status_code == 200, response.text
    assert db_session.get(WorkOrder, response.json()["work_order_id"]).bom_id == rev1.id


def test_open_work_order_import_pins_the_active_bom(db_session, test_user, world):
    db = db_session
    _route(db, world["assembly"], world["center"])
    rev1 = _activate_rev1(db, world)
    table = ParsedTable(
        headers=["wo_number", "part_number", "quantity"],
        rows=[(2, {"wo_number": "WO-ZZ-IMP-1", "part_number": "ZZ-100-TEST-A", "quantity": "3"})],
    )

    response = import_open_work_orders(
        db, table=table, current_user=test_user, company_id=1, audit=AuditService(db, test_user), dry_run=False
    )
    assert response.errors == [] and response.created_count == 1, response.errors
    assert db.get(WorkOrder, response.created_ids[0]).bom_id == rev1.id


def test_open_work_order_import_leaves_the_pin_null_for_a_part_without_a_bom(db_session, test_user, world):
    db = db_session
    bare = _part(db, "ZZ-300-TEST-D", "manufactured")
    _route(db, bare, world["center"])
    table = ParsedTable(
        headers=["wo_number", "part_number", "quantity"],
        rows=[(2, {"wo_number": "WO-ZZ-IMP-2", "part_number": "ZZ-300-TEST-D", "quantity": "1"})],
    )
    response = import_open_work_orders(
        db, table=table, current_user=test_user, company_id=1, audit=AuditService(db, test_user), dry_run=False
    )
    assert response.created_count == 1, response.errors
    assert db.get(WorkOrder, response.created_ids[0]).bom_id is None


def test_mrp_supply_draft_work_order_pins_the_active_bom(client, db_session, admin_headers, admin_user, world):
    """The manufacture branch of ``POST /mrp/actions/{id}/supply-draft`` (``MRPSupplyService._manufacture``)."""
    from app.models.mrp import MRPAction
    from app.services.mrp_service import MRPService

    db = db_session
    # A make sub-assembly (ZZ-200-TEST-B, made here) short for the assembly's released job.
    sub = world["b"]
    sub.part_type = "manufactured"
    sub.lead_time_days = 0
    _route(db, sub, world["center"])
    sub_rev0 = _bom(db, sub, "0", [(world["c"], 1.0)], is_active=False)
    sub_rev1 = _bom(db, sub, "1", [(world["c"], 2.0)])
    _job(db, world, bom_id=world["rev0"].id, component_quantity=2.0 * QTY)
    db.commit()
    assert sub_rev0.id < sub_rev1.id

    run = MRPService(db, 1).run_mrp(admin_user.id, include_safety_stock=False)
    action = db.query(MRPAction).filter_by(mrp_run_id=run.id, part_id=sub.id).one()
    review = client.get(f"/api/v1/mrp/actions/{action.id}/supply-review", headers=admin_headers)
    assert review.status_code == 200, review.text
    review = review.json()
    assert review["kind"] == "work_order", review
    payload = dict(
        request_key="zz-review-0001",
        review_token=review["review_token"],
        quantity=review["quantity"],
        due_date=review["due_date"],
        vendor_id=review["vendor_id"],
        unit_price=review["unit_price"],
        work_center_id=review["work_center_id"],
        notes="ZZ planner reviewed",
    )
    response = client.post(f"/api/v1/mrp/actions/{action.id}/supply-draft", headers=admin_headers, json=payload)
    assert response.status_code == 200, response.text
    supply = db.get(WorkOrder, response.json()["id"])
    assert supply.part_id == sub.id
    assert supply.bom_id == sub_rev1.id


@pytest.mark.parametrize("pinned", [True, False])
def test_laser_child_carries_the_parent_pin_verbatim(db_session, world, pinned):
    db = db_session
    parent = _job(db, world, bom_id=world["rev0"].id if pinned else None, component_quantity=2.0 * QTY)
    rev1 = _activate_rev1(db, world)

    child = _ensure_laser_child_work_order(db, parent_work_order=parent, company_id=1)
    db.flush()
    # A pinned parent's child keeps rev 0 even though rev 1 is now active; a NULL parent pin stays
    # NULL so parent and child follow the active BOM together (never a split pair).
    assert child.bom_id == (world["rev0"].id if pinned else None)
    assert child.bom_id != rev1.id
    db.rollback()


def _save_template(client, headers, work_order_id: int, name: str) -> int:
    response = client.post(TEMPLATES, headers=headers, json={"source_work_order_id": work_order_id, "name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _use_template(client, db: Session, headers, template_id: int) -> WorkOrder:
    response = client.post(f"{TEMPLATES}/{template_id}/use", headers=headers, json={})
    assert response.status_code == 201, response.text
    db.expire_all()
    return db.get(WorkOrder, response.json()["work_order"]["id"])


def test_template_use_keeps_the_captured_pin_after_a_newer_revision_is_active(client, db_session, admin_headers, world):
    db = db_session
    source = _job(db, world, bom_id=world["rev0"].id, component_quantity=2.0 * QTY)
    template_id = _save_template(client, admin_headers, source.id, "ZZ rev 0 job")
    assert db.get(WorkOrderTemplate, template_id).plan_snapshot["bom_id"] == world["rev0"].id
    rev1 = _activate_rev1(db, world)

    used = _use_template(client, db, admin_headers, template_id)
    assert used.status == WorkOrderStatus.DRAFT
    assert used.bom_id == world["rev0"].id != rev1.id


def test_template_use_falls_back_to_the_active_bom_when_the_captured_one_is_deleted(
    client, db_session, admin_headers, world
):
    db = db_session
    source = _job(db, world, bom_id=world["rev0"].id, component_quantity=2.0 * QTY)
    template_id = _save_template(client, admin_headers, source.id, "ZZ deleted pin")
    rev1 = _activate_rev1(db, world)
    rev0 = db.get(BOM, world["rev0"].id)
    rev0.soft_delete(None)
    db.commit()

    assert _use_template(client, db, admin_headers, template_id).bom_id == rev1.id


def test_a_pre_144_stored_snapshot_with_no_bom_id_pins_the_active_bom(client, db_session, admin_headers, world):
    db = db_session
    source = _job(db, world, bom_id=None, component_quantity=2.0 * QTY)
    template_id = _save_template(client, admin_headers, source.id, "ZZ legacy snapshot")
    template = db.get(WorkOrderTemplate, template_id)
    snapshot = dict(template.plan_snapshot)
    snapshot.pop("bom_id", None)  # exactly what a template stored before 144 holds
    template.plan_snapshot = snapshot
    db.commit()
    rev1 = _activate_rev1(db, world)

    assert _use_template(client, db, admin_headers, template_id).bom_id == rev1.id


# --------------------------------------------------------------------------- restore race


def test_restore_that_loses_the_activation_race_is_a_409_and_saves_nothing(client, db_session, admin_headers, world):
    db = db_session
    world["rev0"].status = "draft"
    db.commit()
    assert client.delete(f"/api/v1/bom/{world['rev0'].id}", headers=admin_headers).status_code == 200

    # The probe finds no other active BOM; a concurrent verb activates rev 1 before the COMMIT.
    raced = {"done": False}

    def _activate_concurrently(session):
        if raced["done"]:
            return
        raced["done"] = True
        session.add(BOM(part_id=world["assembly"].id, revision="1", status="released", is_active=True, company_id=1))

    event.listen(db, "before_commit", _activate_concurrently)
    try:
        response = client.post(f"/api/v1/bom/{world['rev0'].id}/restore", headers=admin_headers)
    finally:
        event.remove(db, "before_commit", _activate_concurrently)

    assert raced["done"], "the race hook never ran: the test proves nothing"
    assert response.status_code == 409, response.text
    db.expire_all()
    restored = db.get(BOM, world["rev0"].id)
    assert (restored.is_deleted, restored.is_active) == (True, False)
    assert db.query(BOM).filter(BOM.part_id == world["assembly"].id).count() == 1
    # The restore's audit row was written before the COMMIT and rolled back with it.
    assert db.query(AuditLog).filter(AuditLog.action == "RESTORE").count() == 0

    # Control: with no race the same restore succeeds and writes the row the 409 rolled back, so
    # the zero above is evidence, not an audit query that could never match.
    response = client.post(f"/api/v1/bom/{world['rev0'].id}/restore", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert db.query(AuditLog).filter(AuditLog.action == "RESTORE").count() == 1


# --------------------------------------------------------------------------- where-used, no active revision


def test_where_used_with_no_active_revision_lists_the_newest_once(client, db_session, admin_headers, world):
    db = db_session
    world["rev0"].is_active = False
    db.flush()
    rev1 = _bom(db, world["assembly"], "1", [(world["b"], 3.0)], is_active=False, status="draft")
    _bom(db, world["b"], "A", [(world["c"], 1.0)])
    db.commit()

    rows = client.get(f"/api/v1/parts/{world['b'].id}/where-used", headers=admin_headers).json()["used_in"]
    assert [(row["parent_part_number"], row["bom_revision"]) for row in rows] == [("ZZ-100-TEST-A", "1")]
    # PR 10b: the row says its BOM is not the parent's active revision.
    assert [row["bom_is_active"] for row in rows] == [False]
    b_bom = db.query(BOM).filter(BOM.part_id == world["b"].id).one()
    rows = client.get(f"/api/v1/bom/{b_bom.id}/where-used", headers=admin_headers).json()["used_in"]
    assert [(row["bom_id"], row["bom_revision"]) for row in rows] == [(rev1.id, "1")]


# --------------------------------------------------------------------------- probes read the active revision


def test_unit_setup_reconcile_probe_appends_to_the_active_draft_revision(db_session, world):
    db = db_session
    world["rev0"].is_active = False  # released rev 0 at the LOWER id
    db.flush()
    rev1 = _bom(db, world["assembly"], "1", [(world["b"], 1.0)], status="draft")
    db.commit()

    assert _existing_bom_for_reconcile(db, world["assembly"], 1, lock=False, rollback=False).id == rev1.id


def test_unit_setup_reconcile_probe_refuses_an_active_released_revision_by_its_own_id(db_session, world):
    db = db_session
    world["rev0"].is_active = False
    world["rev0"].status = "draft"  # an inactive DRAFT at the lower id must not be appended to
    db.flush()
    rev1 = _bom(db, world["assembly"], "1", [(world["b"], 1.0)])
    db.commit()

    with pytest.raises(HTTPException) as refused:
        _existing_bom_for_reconcile(db, world["assembly"], 1, lock=False, rollback=False)
    assert refused.value.status_code == 409
    assert f"/bom/{rev1.id}/unrelease" in refused.value.detail


def test_import_probe_describes_the_active_revision_not_a_deleted_one(db_session, world):
    db = db_session
    world["rev0"].soft_delete(None)  # deleted + inactive at the lower id, as DELETE /bom/{id} leaves it
    world["rev0"].is_active = False
    db.flush()
    _bom(db, world["assembly"], "1", [(world["b"], 1.0)])
    db.commit()

    with pytest.raises(HTTPException) as refused:
        _reject_existing_bom(db, world["assembly"], 1, rollback=False)
    assert refused.value.status_code == 400
    assert refused.value.detail == "A BOM already exists for assembly part 'ZZ-100-TEST-A'"


def test_change_log_workbook_reads_the_active_revision_lines(db_session, world):
    db = db_session
    rev1 = _activate_rev1(db, world)  # rev 0: one line; rev 1: two lines

    assert _live_bom(db, 1, world["assembly"].id).id == rev1.id
    sheet = load_change_log_sheet(db, 1, world["assembly"], revision=None)
    assert [(line.find_number, line.quantity) for line in sheet.lines] == [("1", 5.0), ("2", 1.0)]


def test_change_log_workbook_with_one_bom_per_part_is_unchanged(db_session, world):
    db = db_session
    assert _live_bom(db, 1, world["assembly"].id).id == world["rev0"].id
    sheet = load_change_log_sheet(db, 1, world["assembly"], revision=None)
    assert [(line.find_number, line.quantity) for line in sheet.lines] == [("1", 2.0)]


# --------------------------------------------------------------------------- material readiness


def test_material_readiness_still_locks_every_bom_row_of_the_part(db_session, world):
    """The apply-lock scope is the pre-144 one: every BOM row of the part, inactive and deleted
    included, so a concurrent restore/activation of any revision is held off by the lock rather
    than slipping between the two readiness reads. Narrowing it is a PR 7b decision."""
    db = db_session
    wo = _job(db, world, bom_id=None, component_quantity=2.0 * QTY)
    rev1 = _activate_rev1(db, world)
    deleted = _bom(db, world["assembly"], "9", [(world["c"], 1.0)], is_active=False, status="draft")
    deleted.is_deleted = True
    db.commit()

    bom_ids = material_readiness(db, 1, [db.get(WorkOrder, wo.id)], date.today())["bom_ids"]
    assert {rev1.id, world["rev0"].id, deleted.id} <= set(bom_ids)


def test_material_readiness_tenant_scope_holds_with_a_foreign_pin(db_session, world):
    """A pin naming another tenant's BOM id adds nothing: discovery stays company-scoped."""
    from app.models.company import Company

    db = db_session
    db.add(Company(id=2, name="Company 2", slug="company-2", is_active=True))
    db.flush()
    theirs = _bom(db, _part(db, "ZZ-100-TEST-A", "assembly", company_id=2), "0", [], is_active=False)
    wo = _job(db, world, bom_id=theirs.id, component_quantity=2.0 * QTY)

    bom_ids = material_readiness(db, 1, [db.get(WorkOrder, wo.id)], date.today() + timedelta(days=1))["bom_ids"]
    assert theirs.id not in bom_ids
    assert world["rev0"].id in bom_ids


# --------------------------------------------------------------------------- review follow-ups


def test_draft_revision_rename_to_null_is_not_a_false_clash(client, db_session, admin_headers, world):
    """NULLs are distinct under ``uq_boms_company_part_revision``; the probe must not refuse one."""
    db = db_session
    world["rev0"].is_active = False
    world["rev0"].revision = None
    db.flush()
    draft = _bom(db, world["assembly"], "1", [(world["b"], 1.0)], status="draft")
    db.commit()

    response = client.put(f"/api/v1/bom/{draft.id}", json={"revision": None}, headers=admin_headers)
    # Only the probe is under test: before 144 there was no probe, and a NULL label still reaches
    # the pre-existing handling unchanged (``BOMResponse.revision`` is a required str, so that is a
    # 500 at serialization -- a pre-144 defect outside this slice, not this probe's answer).
    assert response.status_code != 409, response.text
    assert "BOM at revision" not in response.text


def test_restore_409_is_reserved_for_the_active_bom_constraint():
    from sqlalchemy.exc import IntegrityError

    from app.api.endpoints.bom import _is_active_bom_clash

    class _Diag:
        def __init__(self, name):
            self.constraint_name = name

    class _PgError(Exception):
        def __init__(self, name):
            super().__init__(name)
            self.diag = _Diag(name)

    def _err(orig):
        return IntegrityError("INSERT", {}, orig)

    assert _is_active_bom_clash(_err(_PgError("uq_boms_company_part_active")))
    assert not _is_active_bom_clash(_err(_PgError("uq_audit_log_sequence_number")))
    assert _is_active_bom_clash(_err(Exception("UNIQUE constraint failed: boms.company_id, boms.part_id")))
    assert not _is_active_bom_clash(
        _err(Exception("UNIQUE constraint failed: boms.company_id, boms.part_id, boms.revision"))
    )
    assert not _is_active_bom_clash(_err(Exception("UNIQUE constraint failed: audit_log.sequence_number")))
