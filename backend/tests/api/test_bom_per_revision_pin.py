"""PR 7a (D18): one BOM per revision, at most one active, and the work-order BOM pin.

``work_orders.bom_id`` (migration 144) records the BOM a job was BUILT from, stamped at every
create door; ``bom_for_work_order`` is the one reader. The verbs that create a second revision's
BOM and activate it are PR 7b, so these tests stage "rev 1 activated" directly in the database
the way that verb will (old row cleared and flushed BEFORE the new one is set active -- the
partial unique index is not deferrable).

Fictitious data only: assembly ZZ-100-TEST-A (rev 0 / rev 1), components ZZ-200-TEST-B and
ZZ-201-TEST-C.
"""

from datetime import date, timedelta
from itertools import product

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.endpoints.work_orders import _get_active_bom, bom_for_work_order
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.completion_cost_service import _estimated_bom_material_cost
from app.services.completion_inventory_service import _resolve_backflush_demand
from app.services.material_readiness_service import material_readiness
from app.services.mrp_service import MRPService

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

QTY = 4


def _part(db: Session, number: str, part_type: str, *, cost: float = 0.0, revision: str = "1", company_id: int = 1):
    part = Part(
        part_number=number,
        name=f"{number} name",
        part_type=part_type,
        unit_of_measure="each",
        standard_cost=cost,
        revision=revision,
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.flush()
    return part


def _bom(db: Session, part: Part, revision: str, lines, *, is_active: bool = True, status: str = "released"):
    bom = BOM(part_id=part.id, revision=revision, status=status, is_active=is_active, company_id=part.company_id)
    db.add(bom)
    db.flush()
    for number, (component, quantity) in enumerate(lines, start=1):
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=number * 10,
                find_number=str(number),
                quantity=quantity,
                item_type="buy",
                line_type="component",
                company_id=part.company_id,
            )
        )
    db.flush()
    return bom


@pytest.fixture
def world(db_session: Session):
    db = db_session
    assembly = _part(db, "ZZ-100-TEST-A", "assembly")
    b = _part(db, "ZZ-200-TEST-B", "purchased", cost=2.0)
    c = _part(db, "ZZ-201-TEST-C", "purchased", cost=3.0)
    rev0 = _bom(db, assembly, "0", [(b, 2.0)])
    center = WorkCenter(name="ZZ Assembly", code="ZZ-ASM", work_center_type="assembly", is_active=True, company_id=1)
    db.add(center)
    db.commit()
    return {"assembly": assembly, "b": b, "c": c, "rev0": rev0, "center": center}


def _activate_rev1(db: Session, world) -> BOM:
    """Stage what PR 7b's activate verb will do: old off, flush, new on."""
    world["rev0"].is_active = False
    db.flush()
    rev1 = _bom(db, world["assembly"], "1", [(world["b"], 5.0), (world["c"], 1.0)])
    db.commit()
    return rev1


def _job(db: Session, world, *, bom_id, component_quantity: float) -> WorkOrder:
    wo = WorkOrder(
        work_order_number=f"WO-ZZ-{bom_id}-{component_quantity}",
        part_id=world["assembly"].id,
        quantity_ordered=QTY,
        status=WorkOrderStatus.RELEASED,
        due_date=date.today() + timedelta(days=5),
        bom_id=bom_id,
        company_id=1,
    )
    db.add(wo)
    db.flush()
    db.add(
        WorkOrderOperation(
            work_order_id=wo.id,
            work_center_id=world["center"].id,
            sequence=10,
            name="ZZ-200-TEST-B - Kit",
            component_part_id=world["b"].id,
            component_quantity=component_quantity,
            company_id=1,
        )
    )
    db.commit()
    db.refresh(wo)
    return wo


# --------------------------------------------------------------------------- create doors


def test_create_stamps_the_active_bom_and_no_bom_leaves_the_pin_null(client, db_session, admin_headers, world):
    payload = {"part_id": world["assembly"].id, "quantity_ordered": QTY, "priority": 3}
    response = client.post("/api/v1/work-orders/?auto_routing=false", json=payload, headers=admin_headers)
    assert response.status_code == 201, response.text
    assert db_session.get(WorkOrder, response.json()["id"]).bom_id == world["rev0"].id

    bare = _part(db_session, "ZZ-300-TEST-D", "manufactured")
    db_session.commit()
    response = client.post(
        "/api/v1/work-orders/?auto_routing=false",
        json={"part_id": bare.id, "quantity_ordered": 1, "priority": 3},
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    assert db_session.get(WorkOrder, response.json()["id"]).bom_id is None


def test_the_pin_is_not_client_settable(client, db_session, admin_headers, world):
    other = _bom(db_session, _part(db_session, "ZZ-400-TEST-E", "assembly"), "0", [(world["b"], 1.0)])
    db_session.commit()
    payload = {"part_id": world["assembly"].id, "quantity_ordered": QTY, "priority": 3, "bom_id": other.id}
    response = client.post("/api/v1/work-orders/?auto_routing=false", json=payload, headers=admin_headers)
    assert response.status_code == 201, response.text
    assert db_session.get(WorkOrder, response.json()["id"]).bom_id == world["rev0"].id


def test_duplicate_keeps_the_source_pin_after_a_newer_revision_is_active(client, db_session, admin_headers, world):
    pinned = _job(db_session, world, bom_id=world["rev0"].id, component_quantity=2.0 * QTY)
    legacy = _job(db_session, world, bom_id=None, component_quantity=2.0 * QTY)
    rev1 = _activate_rev1(db_session, world)

    response = client.post(
        f"/api/v1/work-orders/{pinned.id}/duplicate", json={"quantity_ordered": QTY}, headers=admin_headers
    )
    assert response.status_code in (200, 201), response.text
    assert db_session.get(WorkOrder, response.json()["work_order"]["id"]).bom_id == world["rev0"].id

    # A pre-144 source (NULL pin) pins the ACTIVE BOM, like any create door.
    response = client.post(
        f"/api/v1/work-orders/{legacy.id}/duplicate", json={"quantity_ordered": QTY}, headers=admin_headers
    )
    assert response.status_code in (200, 201), response.text
    assert db_session.get(WorkOrder, response.json()["work_order"]["id"]).bom_id == rev1.id


# --------------------------------------------------------------------------- the pin holds


def test_a_pinned_job_keeps_rev_0_everywhere_after_rev_1_is_activated(client, db_session, admin_headers, world):
    db = db_session
    wo = _job(db, world, bom_id=world["rev0"].id, component_quantity=2.0 * QTY)
    rev1 = _activate_rev1(db, world)

    # GET reconcile: component_quantity is NOT re-derived from rev 1.
    response = client.get(f"/api/v1/work-orders/{wo.id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    db.expire_all()
    assert db.query(WorkOrderOperation).filter_by(work_order_id=wo.id).one().component_quantity == 2.0 * QTY

    # Material requirements.
    body = client.get(f"/api/v1/work-orders/{wo.id}/material-requirements", headers=admin_headers).json()
    assert (body["bom_id"], body["bom_revision"]) == (world["rev0"].id, "0")
    assert [(m["part_id"], m["quantity_required"]) for m in body["materials"]] == [(world["b"].id, 2.0 * QTY)]

    wo = db.get(WorkOrder, wo.id)
    # Job cost: rev 0 is 2 x $2 per unit.
    assert _estimated_bom_material_cost(db, wo, 1, float(QTY)) == pytest.approx(2.0 * 2.0 * QTY)
    # Backflush demand at completion.
    wo.quantity_complete = QTY
    assert dict(_resolve_backflush_demand(db, wo, 1).demand) == {world["b"].id: pytest.approx(2.0 * QTY)}
    db.rollback()
    # MRP by work order.
    requirements = MRPService(db, 1).get_work_order_requirements(date.today() + timedelta(days=30))
    assert {(r["part_id"], r["quantity"]) for r in requirements if r["source_id"] == wo.id} == {
        (world["b"].id, 2.0 * QTY)
    }
    # Material-readiness discovery reads (and would lock) the pinned, now-inactive BOM.
    assert world["rev0"].id in material_readiness(db, 1, [db.get(WorkOrder, wo.id)], date.today())["bom_ids"]
    assert rev1.id in material_readiness(db, 1, [db.get(WorkOrder, wo.id)], date.today())["bom_ids"]


def test_a_null_pin_follows_the_active_bom_exactly_as_before(client, db_session, admin_headers, world):
    db = db_session
    wo = _job(db, world, bom_id=None, component_quantity=2.0 * QTY)
    rev1 = _activate_rev1(db, world)

    assert client.get(f"/api/v1/work-orders/{wo.id}", headers=admin_headers).status_code == 200
    db.expire_all()
    assert db.query(WorkOrderOperation).filter_by(work_order_id=wo.id).one().component_quantity == 5.0 * QTY
    body = client.get(f"/api/v1/work-orders/{wo.id}/material-requirements", headers=admin_headers).json()
    assert (body["bom_id"], body["bom_revision"]) == (rev1.id, "1")
    wo = db.get(WorkOrder, wo.id)
    assert _estimated_bom_material_cost(db, wo, 1, float(QTY)) == pytest.approx((5.0 * 2.0 + 3.0) * QTY)


def test_null_pin_resolution_is_byte_identical_to_the_pre_144_resolver(db_session, world):
    """Regression for every pre-144 work order: NULL pin == ``_get_active_bom`` in every BOM state."""
    db = db_session
    wo = _job(db, world, bom_id=None, component_quantity=1.0)
    bom = world["rev0"]
    for is_active, is_deleted, include_deleted in product((True, False, None), (False, True), (False, True)):
        bom.is_active, bom.is_deleted = is_active, is_deleted
        db.flush()
        expected = _get_active_bom(db, wo.part_id, 1, include_deleted=include_deleted)
        assert bom_for_work_order(db, wo, 1, include_deleted=include_deleted) is expected, (
            is_active,
            is_deleted,
            include_deleted,
        )
    # No BOM at all, and a part-less (standalone laser) job.
    assert bom_for_work_order(db, WorkOrder(part_id=None, bom_id=None), 1) is None


def test_a_pinned_bom_that_is_still_the_active_one_resolves_like_the_active_resolver(db_session, world):
    """While no newer revision exists (all 7a can produce), a pinned job resolves identically."""
    db = db_session
    wo = _job(db, world, bom_id=world["rev0"].id, component_quantity=1.0)
    bom = world["rev0"]
    for is_active, is_deleted, include_deleted in product((True, False), (False, True), (False, True)):
        if not is_active and not is_deleted:
            continue  # unreachable in 7a: only DELETE /bom/{id} clears is_active
        bom.is_active, bom.is_deleted = is_active, is_deleted
        db.flush()
        expected = _get_active_bom(db, wo.part_id, 1, include_deleted=include_deleted)
        assert bom_for_work_order(db, wo, 1, include_deleted=include_deleted) is expected


def test_a_pin_to_another_part_or_tenant_is_not_trusted(db_session, world):
    db = db_session
    other = _bom(db, _part(db, "ZZ-500-TEST-F", "assembly"), "0", [(world["b"], 9.0)])
    wo = _job(db, world, bom_id=other.id, component_quantity=1.0)
    assert bom_for_work_order(db, wo, 1).id == world["rev0"].id


# --------------------------------------------------------------------------- uniqueness


def test_a_second_active_bom_for_a_part_is_refused(db_session, world):
    with pytest.raises(IntegrityError):
        _bom(db_session, world["assembly"], "1", [(world["b"], 1.0)], is_active=True)
    db_session.rollback()


def test_two_tenants_each_hold_rev_0_of_the_same_part_number(db_session, world):
    db = db_session
    db.add(Company(id=2, name="Company 2", slug="company-2", is_active=True))
    db.flush()
    theirs = _part(db, "ZZ-100-TEST-A", "assembly", company_id=2)
    component = _part(db, "ZZ-200-TEST-B", "purchased", company_id=2)
    _bom(db, theirs, "0", [(component, 1.0)])
    db.commit()
    assert db.query(BOM).filter(BOM.revision == "0").count() == 2


def test_create_still_refuses_a_second_bom_for_a_part_at_a_new_revision(client, db_session, admin_headers, world):
    response = client.post(
        "/api/v1/bom/",
        json={"part_id": world["assembly"].id, "revision": "1", "items": []},
        headers=admin_headers,
    )
    assert response.status_code == 400, response.text
    assert db_session.query(BOM).filter(BOM.part_id == world["assembly"].id).count() == 1


def test_renaming_a_draft_onto_a_taken_revision_label_is_a_409(client, db_session, admin_headers, world):
    db = db_session
    world["rev0"].is_active = False
    db.flush()
    draft = _bom(db, world["assembly"], "1", [(world["b"], 1.0)], status="draft")
    db.commit()
    response = client.put(f"/api/v1/bom/{draft.id}", json={"revision": "0"}, headers=admin_headers)
    assert response.status_code == 409, response.text
    db.expire_all()
    assert db.get(BOM, draft.id).revision == "1"
    # A free label still renames.
    response = client.put(f"/api/v1/bom/{draft.id}", json={"revision": "2"}, headers=admin_headers)
    assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- restore


def test_restore_comes_back_inactive_when_another_revision_is_active(client, db_session, admin_headers, world):
    db = db_session
    world["rev0"].status = "draft"
    db.commit()
    assert client.delete(f"/api/v1/bom/{world['rev0'].id}", headers=admin_headers).status_code == 200
    rev1 = _bom(db, world["assembly"], "1", [(world["b"], 1.0)], is_active=True)
    db.commit()

    response = client.post(f"/api/v1/bom/{world['rev0'].id}/restore", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is False
    db.expire_all()
    restored = db.get(BOM, world["rev0"].id)
    assert (restored.is_deleted, restored.is_active) == (False, False)
    assert db.get(BOM, rev1.id).is_active is True


def test_restore_with_no_other_active_bom_is_unchanged(client, db_session, admin_headers, world):
    db = db_session
    world["rev0"].status = "draft"
    db.commit()
    assert client.delete(f"/api/v1/bom/{world['rev0'].id}", headers=admin_headers).status_code == 200
    response = client.post(f"/api/v1/bom/{world['rev0'].id}/restore", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"message": "BOM restored", "bom_id": world["rev0"].id}
    db.expire_all()
    assert db.get(BOM, world["rev0"].id).is_active is True


# --------------------------------------------------------------------------- one result per part


def _two_revision_parent(db: Session, world) -> BOM:
    world["rev0"].is_active = False
    db.flush()
    rev1 = _bom(db, world["assembly"], "1", [(world["b"], 3.0)])
    _bom(db, world["b"], "A", [(world["c"], 1.0)])  # so /bom/{id}/where-used has a BOM to start from
    db.commit()
    return rev1


def test_where_used_lists_a_two_revision_parent_once_under_its_active_revision(
    client, db_session, admin_headers, world
):
    _two_revision_parent(db_session, world)
    rows = client.get(f"/api/v1/parts/{world['b'].id}/where-used", headers=admin_headers).json()["used_in"]
    assert [(row["parent_part_number"], row["bom_revision"]) for row in rows] == [("ZZ-100-TEST-A", "1")]

    b_bom = db_session.query(BOM).filter(BOM.part_id == world["b"].id).one()
    rows = client.get(f"/api/v1/bom/{b_bom.id}/where-used", headers=admin_headers).json()["used_in"]
    assert [(row["parent_part_number"], row["bom_revision"]) for row in rows] == [("ZZ-100-TEST-A", "1")]


def test_setup_counts_a_two_revision_part_once(client, db_session, admin_headers, world):
    _two_revision_parent(db_session, world)
    response = client.get("/api/v1/setup/health", headers=admin_headers)
    if response.status_code == 404:
        pytest.skip("setup health route not mounted at this path")
    assert response.status_code == 200, response.text
    counts = {step["key"]: step.get("count") for step in response.json().get("steps", [])}
    # Two BOM-bearing parts: the assembly (two revisions) and ZZ-200-TEST-B.
    assert counts.get("boms") == 2
