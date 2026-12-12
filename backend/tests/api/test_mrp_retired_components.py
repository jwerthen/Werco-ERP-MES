"""Unit change log PR 14: MRP stops planning demand for retired BOM components.

A BOM line whose component part is deleted, inactive (``is_active`` false or NULL -- owner Q1,
2026-12-12) or not a part of the run's company creates no MRP demand, and every such line is
reported on the run (migration 148: ``total_skipped_lines`` + the first 200 ``skipped_lines``).
The predicate is PR 12b's, factored into ``bom_revision_service.dead_component_reason``; this
file pins every seam that reads it:

* **The explosion.** Only the live sibling plans; each dead line is reported once with its
  reason; a dead MAKE subassembly suppresses its subtree and only it is reported; a part both
  deleted and customer-supplied is reported as dead; an alternate dead line is ignored, not
  reported; a pinned (migration 144) BOM's dead line is skipped the same way; a work order whose
  OWN part is deleted is not exploded and is reported once, while an inactive one still plans.
* **Tenant scope.** A mis-parented line pointing at another company's part is skipped and
  reported ``not_in_company`` without naming it -- that part's number appears nowhere in any
  response -- and an ARQ fan-out over two companies reports each one's own skips only.
* **Reactivation.** The audited ``POST /parts/{id}/activate`` brings the demand back on the next
  run, and the line leaves the report.
* **AUTO_DRAFT.** An action minted while the part was live is refused with
  ``RETIRED_PART_SUPPLY_DETAIL`` before any vendor is chosen; the sibling still drafts.
* **The supply review.** Its 409 for a retired part is unchanged, and on a live part whose BOM also
  has dead lines it still returns the right quantity (skip entries never reach its
  ``r['part_id']`` filter).
* **The report.** Capped at 200 entries with the exact count; persisted by the cron path; a REVIEW
  run with skips and no actions sends no notification; ``GET /mrp/runs`` carries the count only
  and ``GET /mrp/runs/{id}`` (hand-built) carries both.
* **Predicate parity** between the pure reason and ``dead_component_lines``' SQL, and the
  migration-148 columns (model mirror, guarded upgrade, real downgrade).

Fictitious data only: ``ZZ-900-TEST-A`` (assembly), ``ZZ-901-TEST-B`` (live), ``ZZ-902-TEST-C``
(deleted), ``ZZ-903-TEST-D`` (inactive), ``ZZ-904-TEST-E`` (``is_active`` NULL), MAKE subassembly
``ZZ-905-TEST-F`` with child ``ZZ-906-TEST-G``, work orders ``WO-TEST-1401``..``WO-TEST-1403``.
"""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

import pytest
import sqlalchemy as sa
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import app.jobs.mrp_jobs as mrp_jobs
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.mrp import MRPAction, MRPRequirement, MRPRun, MRPRunStatus, PlanningAction
from app.models.part import Part
from app.models.purchasing import PurchaseOrderLine, Vendor
from app.models.user import UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services.bom_revision_service import dead_component_lines, dead_component_reason, tenant_component_parts
from app.services.mrp_auto_service import MRPAutoMode, MRPAutoService
from app.services.mrp_service import (
    CUSTOMER_SUPPLIED_SUPPLY_DETAIL,
    MRP_SKIPPED_LINES_CAP,
    RETIRED_PART_SUPPLY_DETAIL,
    MRPService,
)
from tests.api.test_backflush_lot_policy import headers_for, make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_A = 1
COMPANY_B = 2
REFUSAL = RETIRED_PART_SUPPLY_DETAIL
FOREIGN_NUMBER = "ZZ-999-TEST-X"


def test_the_refusal_text_is_real_and_distinct():
    assert isinstance(REFUSAL, str) and "inactive" in REFUSAL and "deleted" in REFUSAL
    assert REFUSAL != CUSTOMER_SUPPLIED_SUPPLY_DETAIL
    assert MRP_SKIPPED_LINES_CAP == 200


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _company(db: Session, company_id: int) -> None:
    if db.query(Company).filter(Company.id == company_id).first() is None:
        db.add(Company(id=company_id, name=f"ZZ Test Co {company_id}", slug=f"zz-test-{company_id}", is_active=True))
        db.commit()


def _part(
    db: Session,
    number: str,
    part_type: str = "purchased",
    *,
    state: str = "live",
    company_id: int = COMPANY_A,
    customer_supplied: bool = False,
) -> Part:
    _company(db, company_id)
    part = Part(
        part_number=number,
        name=f"{number} name",
        part_type=part_type,
        unit_of_measure="each",
        lead_time_days=0,
        safety_stock=0,
        is_active=True,
        customer_supplied=customer_supplied,
        company_id=company_id,
    )
    db.add(part)
    db.flush()
    _set_state(part, state)
    db.commit()
    db.refresh(part)
    return part


def _set_state(part: Part, state: str) -> None:
    if state == "deleted":
        part.is_deleted = True
        part.is_active = False  # a soft delete always forces the mask too (parts.delete_part)
    elif state == "inactive":
        part.is_active = False
    elif state == "null":
        part.is_active = None
    else:
        assert state == "live"


def _bom(
    db: Session,
    part: Part,
    lines: List[Tuple[Part, float]],
    *,
    revision: str = "A",
    active: bool = True,
    make: Tuple[Part, ...] = (),
    alternates: Tuple[Part, ...] = (),
    company_id: int = COMPANY_A,
) -> BOM:
    bom = BOM(part_id=part.id, revision=revision, is_active=active, status="released", company_id=company_id)
    db.add(bom)
    db.flush()
    for index, (component, quantity) in enumerate(lines, start=1):
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=index * 10,
                quantity=quantity,
                item_type="make" if component in make else "buy",
                line_type="component",
                scrap_factor=0.0,
                lead_time_offset=0,
                is_alternate=component in alternates,
                company_id=company_id,
            )
        )
    db.commit()
    db.refresh(bom)
    return bom


def _foreign_line(db: Session, bom: BOM, foreign: Part, item_number: int, quantity: float = 1.0) -> BOMItem:
    """A mis-parented line (written before the line doors were scoped): this company's BOM, another's part."""
    line = BOMItem(
        bom_id=bom.id,
        component_part_id=foreign.id,
        item_number=item_number,
        quantity=quantity,
        item_type="buy",
        line_type="component",
        scrap_factor=0.0,
        lead_time_offset=0,
        company_id=bom.company_id,
    )
    db.add(line)
    db.commit()
    db.refresh(line)
    return line


def _wo(
    db: Session,
    part: Part,
    number: str,
    quantity: float = 5,
    *,
    bom_id: Optional[int] = None,
    company_id: int = COMPANY_A,
) -> WorkOrder:
    wo = WorkOrder(
        work_order_number=number,
        customer_name="ZZ Test Customer",
        part_id=part.id,
        bom_id=bom_id,
        quantity_ordered=quantity,
        quantity_complete=0,
        quantity_scrapped=0,
        status=WorkOrderStatus.IN_PROGRESS,
        priority=5,
        due_date=date.today() + timedelta(days=30),
        company_id=company_id,
    )
    db.add(wo)
    db.commit()
    db.refresh(wo)
    return wo


def _run(db: Session, company_id: int = COMPANY_A) -> MRPRun:
    run = MRPService(db, company_id).run_mrp(user_id=None)
    assert run.status == MRPRunStatus.COMPLETE, run.error_message
    db.expire_all()
    return db.get(MRPRun, run.id)


def _requirements(db: Session, run: MRPRun) -> Dict[int, Tuple[float, float]]:
    """part_id -> (required, shortage); one due date per part in these fixtures."""
    out = {}
    for row in db.query(MRPRequirement).filter(MRPRequirement.mrp_run_id == run.id).all():
        assert row.part_id not in out
        out[row.part_id] = (float(row.quantity_required), float(row.quantity_shortage))
    return out


def _actions(db: Session, run: MRPRun) -> Dict[int, Tuple[PlanningAction, float]]:
    out = {}
    for row in db.query(MRPAction).filter(MRPAction.mrp_run_id == run.id).all():
        assert row.part_id not in out
        out[row.part_id] = (row.action_type, float(row.quantity))
    return out


def _skips(run: MRPRun) -> List[Tuple[str, Optional[str], str, float]]:
    """(work order, component number, reason, quantity) per stored entry, in stored order."""
    return [
        (e["work_order_number"], e["component_part_number"], e["reason"], e["quantity_skipped"])
        for e in run.skipped_lines
    ]


@pytest.fixture
def world(db_session: Session) -> SimpleNamespace:
    """ZZ-900-TEST-A's active BOM: B 2/u (live), C 1/u (deleted), D 3/u (inactive), E 4/u (NULL)."""
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    b = _part(db_session, "ZZ-901-TEST-B")
    c = _part(db_session, "ZZ-902-TEST-C", state="deleted")
    d = _part(db_session, "ZZ-903-TEST-D", state="inactive")
    e = _part(db_session, "ZZ-904-TEST-E", state="null")
    bom = _bom(db_session, a, [(b, 2.0), (c, 1.0), (d, 3.0), (e, 4.0)])
    return SimpleNamespace(a=a, b=b, c=c, d=d, e=e, bom=bom)


# ===========================================================================
# 1. The explosion
# ===========================================================================


def test_only_the_live_component_plans_and_each_dead_line_is_reported_once(db_session: Session, world):
    wo = _wo(db_session, world.a, "WO-TEST-1401", 5)

    run = _run(db_session)

    # By hand: B is 2 per x 5 = 10, nothing on hand, no safety stock.
    assert _requirements(db_session, run) == {world.b.id: (10.0, 10.0)}
    assert _actions(db_session, run) == {world.b.id: (PlanningAction.ORDER, 10.0)}
    assert (run.total_parts_analyzed, run.total_requirements, run.total_actions) == (1, 1, 1)
    assert run.total_skipped_lines == 3
    assert _skips(run) == [
        ("WO-TEST-1401", "ZZ-902-TEST-C", "deleted", 5.0),
        ("WO-TEST-1401", "ZZ-903-TEST-D", "inactive", 15.0),
        ("WO-TEST-1401", "ZZ-904-TEST-E", "inactive", 20.0),
    ]
    c_line = db_session.query(BOMItem).filter_by(bom_id=world.bom.id, component_part_id=world.c.id).one()
    assert run.skipped_lines[0] == {
        "kind": "bom_line",
        "work_order_id": wo.id,
        "work_order_number": "WO-TEST-1401",
        "bom_id": world.bom.id,
        "bom_revision": "A",
        "bom_item_id": c_line.id,
        "item_number": 20,
        "component_part_id": world.c.id,
        "component_part_number": "ZZ-902-TEST-C",
        "reason": "deleted",
        "quantity_skipped": 5.0,
        "bom_level": 0,
    }


def test_a_null_is_active_counts_as_inactive(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    e = _part(db_session, "ZZ-904-TEST-E", state="null")
    _bom(db_session, a, [(e, 4.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)
    db_session.refresh(e)
    assert e.is_active is None

    run = _run(db_session)

    assert _requirements(db_session, run) == {}
    assert _skips(run) == [("WO-TEST-1401", "ZZ-904-TEST-E", "inactive", 20.0)]


def test_a_dead_make_subassembly_suppresses_its_subtree_and_only_it_is_reported(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    b = _part(db_session, "ZZ-901-TEST-B")
    f = _part(db_session, "ZZ-905-TEST-F", "manufactured", state="inactive")
    g = _part(db_session, "ZZ-906-TEST-G")
    _bom(db_session, a, [(b, 1.0), (f, 2.0)], make=(f,))
    _bom(db_session, f, [(g, 3.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)

    run = _run(db_session)

    assert _requirements(db_session, run) == {b.id: (5.0, 5.0)}
    assert _skips(run) == [("WO-TEST-1401", "ZZ-905-TEST-F", "inactive", 10.0)]

    # Positive control: live, F and G both plan (2 x 5 = 10, then 3 x 10 = 30).
    f.is_active = True
    db_session.commit()
    live = _run(db_session)
    assert _requirements(db_session, live) == {b.id: (5.0, 5.0), f.id: (10.0, 10.0), g.id: (30.0, 30.0)}
    assert live.total_skipped_lines == 0 and live.skipped_lines == []


def test_a_part_both_deleted_and_customer_supplied_is_reported_as_dead(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    c = _part(db_session, "ZZ-902-TEST-C", state="deleted", customer_supplied=True)
    _bom(db_session, a, [(c, 1.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)

    run = _run(db_session)

    assert _requirements(db_session, run) == {}
    assert _skips(run) == [("WO-TEST-1401", "ZZ-902-TEST-C", "deleted", 5.0)]


def test_a_foreign_component_is_skipped_and_never_named(client: TestClient, db_session: Session, world):
    foreign = _part(db_session, FOREIGN_NUMBER, company_id=COMPANY_B)
    line = _foreign_line(db_session, world.bom, foreign, item_number=90, quantity=6.0)
    _wo(db_session, world.a, "WO-TEST-1401", 5)
    admin = make_user(db_session, role=UserRole.ADMIN)
    headers = headers_for(admin)

    created = client.post("/api/v1/mrp/runs", headers=headers, json={})
    assert created.status_code == status.HTTP_200_OK, created.text
    assert created.json()["total_skipped_lines"] == 4
    detail = client.get(f"/api/v1/mrp/runs/{created.json()['id']}", headers=headers)
    assert detail.status_code == status.HTTP_200_OK, detail.text

    entry = next(e for e in detail.json()["skipped_lines"] if e["bom_item_id"] == line.id)
    assert entry["reason"] == "not_in_company"
    assert entry["component_part_id"] is None and entry["component_part_number"] is None
    assert entry["quantity_skipped"] == 30.0
    # The other company's part is never materialised into anything the caller can read.
    for response in (created, detail, client.get("/api/v1/mrp/runs", headers=headers)):
        assert FOREIGN_NUMBER not in response.text
        assert f'"component_part_id":{foreign.id}' not in response.text.replace(" ", "")
    assert foreign.id not in _requirements(db_session, db_session.get(MRPRun, created.json()["id"]))


def test_a_line_row_of_another_company_is_not_read(db_session: Session):
    """The explosion reads the BOM's lines tenant-scoped (never ``bom.items``): a stray line row
    stamped with another company is not this company's demand, and not this company's report."""
    _company(db_session, COMPANY_B)
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    b = _part(db_session, "ZZ-901-TEST-B")
    g = _part(db_session, "ZZ-906-TEST-G")
    bom = _bom(db_session, a, [(b, 1.0)])
    db_session.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=g.id,
            item_number=90,
            quantity=7.0,
            item_type="buy",
            line_type="component",
            scrap_factor=0.0,
            lead_time_offset=0,
            company_id=COMPANY_B,
        )
    )
    db_session.commit()
    _wo(db_session, a, "WO-TEST-1401", 5)

    run = _run(db_session)

    assert _requirements(db_session, run) == {b.id: (5.0, 5.0)}
    assert run.total_skipped_lines == 0


def test_an_alternate_dead_line_is_ignored_not_reported(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    b = _part(db_session, "ZZ-901-TEST-B")
    d = _part(db_session, "ZZ-903-TEST-D", state="inactive")
    _bom(db_session, a, [(b, 1.0), (d, 1.0)], alternates=(d,))
    _wo(db_session, a, "WO-TEST-1401", 5)

    run = _run(db_session)

    assert _requirements(db_session, run) == {b.id: (5.0, 5.0)}
    assert run.total_skipped_lines == 0 and run.skipped_lines == []


def test_a_pinned_bom_with_a_dead_line_is_skipped_the_same_way(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    b = _part(db_session, "ZZ-901-TEST-B")
    d = _part(db_session, "ZZ-903-TEST-D", state="inactive")
    rev0 = _bom(db_session, a, [(b, 1.0), (d, 2.0)], revision="0", active=False)
    _bom(db_session, a, [(b, 9.0)], revision="1", active=True)
    _wo(db_session, a, "WO-TEST-1401", 5, bom_id=rev0.id)

    run = _run(db_session)

    assert _requirements(db_session, run) == {b.id: (5.0, 5.0)}  # rev 0's 1 per, not rev 1's 9
    assert [(e["bom_id"], e["bom_revision"], e["component_part_number"]) for e in run.skipped_lines] == [
        (rev0.id, "0", "ZZ-903-TEST-D")
    ]


def test_a_line_reached_on_two_paths_of_one_work_order_is_reported_once(db_session: Session):
    """Two MAKE lines into the same subassembly: its dead child line is one entry, quantity summed."""
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    f = _part(db_session, "ZZ-905-TEST-F", "manufactured")
    d = _part(db_session, "ZZ-903-TEST-D", state="inactive")
    _bom(db_session, a, [(f, 1.0), (f, 2.0)], make=(f,))
    _bom(db_session, f, [(d, 4.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)
    _wo(db_session, a, "WO-TEST-1402", 1)

    run = _run(db_session)

    # Per work order: (1 + 2) x qty x 4 -- one entry each, never one per path.
    assert _skips(run) == [
        ("WO-TEST-1401", "ZZ-903-TEST-D", "inactive", 60.0),
        ("WO-TEST-1402", "ZZ-903-TEST-D", "inactive", 12.0),
    ]
    assert {e["bom_level"] for e in run.skipped_lines} == {1}
    assert run.total_skipped_lines == 2


def test_a_work_order_on_a_deleted_part_is_not_exploded_but_an_inactive_one_still_plans(db_session: Session):
    b = _part(db_session, "ZZ-901-TEST-B")
    gone = _part(db_session, "ZZ-905-TEST-F", "manufactured")
    paused = _part(db_session, "ZZ-906-TEST-G", "manufactured")
    gone_bom = _bom(db_session, gone, [(b, 2.0)])
    _bom(db_session, paused, [(b, 3.0)])
    gone_wo = _wo(db_session, gone, "WO-TEST-1401", 5)
    _wo(db_session, paused, "WO-TEST-1402", 5)
    _set_state(gone, "deleted")
    _set_state(paused, "inactive")
    db_session.commit()

    run = _run(db_session)

    # Only the inactive part's job plans its components: 3 x 5.
    assert _requirements(db_session, run) == {b.id: (15.0, 15.0)}
    assert run.total_skipped_lines == 1
    assert run.skipped_lines == [
        {
            "kind": "work_order_part",
            "work_order_id": gone_wo.id,
            "work_order_number": "WO-TEST-1401",
            "bom_id": gone_bom.id,
            "bom_revision": "A",
            "bom_item_id": None,
            "item_number": None,
            "component_part_id": gone.id,
            "component_part_number": "ZZ-905-TEST-F",
            "reason": "deleted",
            "quantity_skipped": 5.0,
            "bom_level": None,
        }
    ]


def test_reactivation_brings_the_demand_back_on_the_next_run(client: TestClient, db_session: Session, world):
    _wo(db_session, world.a, "WO-TEST-1401", 5)
    before = _run(db_session)
    assert world.d.id not in _requirements(db_session, before)

    manager = make_user(db_session, role=UserRole.MANAGER)
    response = client.post(
        f"/api/v1/parts/{world.d.id}/activate", headers=headers_for(manager), json={"reason": "ZZ test reactivation"}
    )
    assert response.status_code == status.HTTP_200_OK, response.text

    after = _run(db_session)
    assert _requirements(db_session, after)[world.d.id] == (15.0, 15.0)
    assert [number for _, number, _, _ in _skips(after)] == ["ZZ-902-TEST-C", "ZZ-904-TEST-E"]
    assert after.total_skipped_lines == 2


# ===========================================================================
# 2. calculate_shortages_and_actions backstop
# ===========================================================================


def test_the_shortage_calculation_never_plans_a_retired_part(db_session: Session, world):
    planner = MRPService(db_session, COMPANY_A)
    aggregated = planner.aggregate_requirements(
        [
            {
                "part_id": part.id,
                "part_number": part.part_number,
                "part_name": part.name,
                "part_type": "purchased",
                "quantity": 3.0,
                "required_date": date.today() + timedelta(days=30),
            }
            for part in (world.b, world.c, world.d, world.e)
        ]
    )
    requirements, actions = planner.calculate_shortages_and_actions(aggregated)
    assert {r.part_id for r in requirements} == {world.b.id}
    assert {a.part_id for a in actions} == {world.b.id}


# ===========================================================================
# 3. AUTO_DRAFT refusal
# ===========================================================================


def _vendor(db: Session, part: Part) -> Vendor:
    from app.models.supplier_part import SupplierPartMapping

    vendor = Vendor(code=f"ZZV-{part.id}", name=f"ZZ Invented Supply {part.id}", company_id=COMPANY_A, is_active=True)
    db.add(vendor)
    db.flush()
    db.add(
        SupplierPartMapping(
            company_id=COMPANY_A,
            vendor_id=vendor.id,
            part_id=part.id,
            supplier_part_number=f"ZZ-SP-{part.id}",
            is_active=True,
        )
    )
    db.commit()
    return vendor


def _spy(monkeypatch, name: str) -> List[int]:
    calls: List[int] = []
    original = getattr(MRPAutoService, name)

    def _wrapper(self, *args, **kwargs):
        first = args[0]
        calls.append(getattr(first, "id", first))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MRPAutoService, name, _wrapper)
    return calls


@pytest.mark.parametrize("retire", ["inactive", "deleted"])
def test_an_order_minted_while_live_is_refused_before_a_vendor_is_chosen(db_session: Session, monkeypatch, retire):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    b = _part(db_session, "ZZ-901-TEST-B")
    d = _part(db_session, "ZZ-903-TEST-D")
    _bom(db_session, a, [(b, 1.0), (d, 2.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)
    _vendor(db_session, b)
    _vendor(db_session, d)
    run = _run(db_session)
    stale = db_session.query(MRPAction).filter_by(mrp_run_id=run.id, part_id=d.id).one()
    control = db_session.query(MRPAction).filter_by(mrp_run_id=run.id, part_id=b.id).one()
    assert stale.action_type == control.action_type == PlanningAction.ORDER

    _set_state(d, retire)  # retired AFTER the action was minted
    db_session.commit()
    vendor_lookups = _spy(monkeypatch, "_get_preferred_vendor")

    results = MRPAutoService(db_session, COMPANY_A).process_actions([stale, control], MRPAutoMode.AUTO_DRAFT)

    assert results == {"pos_created": 1, "manufacture_left_for_review": 0, "actions_processed": 1, "errors": 1}
    assert vendor_lookups == [b.id]
    db_session.expire_all()
    stale = db_session.get(MRPAction, stale.id)
    assert stale.error_message == REFUSAL
    assert stale.processed is False and stale.result_po_id is None
    assert sorted(line.part_id for line in db_session.query(PurchaseOrderLine).all()) == [b.id]


def test_a_manufacture_for_a_retired_part_is_an_error_not_left_for_review(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    f = _part(db_session, "ZZ-905-TEST-F", "manufactured")
    _bom(db_session, a, [(f, 1.0)], make=(f,))
    _wo(db_session, a, "WO-TEST-1401", 5)
    run = _run(db_session)
    stale = db_session.query(MRPAction).filter_by(mrp_run_id=run.id, part_id=f.id).one()
    assert stale.action_type == PlanningAction.MANUFACTURE

    _set_state(f, "inactive")
    db_session.commit()
    results = MRPAutoService(db_session, COMPANY_A).process_actions([stale], MRPAutoMode.AUTO_DRAFT)

    assert results == {"pos_created": 0, "manufacture_left_for_review": 0, "actions_processed": 0, "errors": 1}
    db_session.expire_all()
    assert db_session.get(MRPAction, stale.id).error_message == REFUSAL


# ===========================================================================
# 4. The supply review
# ===========================================================================


def _purchasable(db: Session, part: Part) -> None:
    vendor = Vendor(code=f"ZZR-{part.id}", name=f"ZZ Review Supply {part.id}", company_id=COMPANY_A, is_active=True)
    db.add(vendor)
    db.flush()
    part.primary_supplier_id = vendor.id
    part.standard_cost = 4.0
    db.commit()


def test_the_supply_review_quantity_ignores_skip_entries(client: TestClient, db_session: Session, world):
    """A live part whose WO BOM also has dead lines: the review re-plans through the same code and
    gets 10 (2 x 5), and the requirement list it filters never holds a skip entry."""
    _wo(db_session, world.a, "WO-TEST-1401", 5)
    _purchasable(db_session, world.b)
    run = _run(db_session)
    action = db_session.query(MRPAction).filter_by(mrp_run_id=run.id, part_id=world.b.id).one()

    planner = MRPService(db_session, COMPANY_A)
    requirements = planner.get_work_order_requirements(date.today() + timedelta(days=90))
    assert {r["part_id"] for r in requirements} == {world.b.id}
    assert all("reason" not in r for r in requirements)
    assert len(planner.last_skipped_lines) == 3

    admin = make_user(db_session, role=UserRole.ADMIN)
    review = client.get(f"/api/v1/mrp/actions/{action.id}/supply-review", headers=headers_for(admin))
    assert review.status_code == status.HTTP_200_OK, review.text
    assert review.json()["blocked_reason"] is None
    assert review.json()["quantity"] == 10


def test_the_supply_review_still_refuses_a_part_retired_after_the_run(client: TestClient, db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    d = _part(db_session, "ZZ-903-TEST-D")
    _bom(db_session, a, [(d, 2.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)
    _purchasable(db_session, d)
    run = _run(db_session)
    action = db_session.query(MRPAction).filter_by(mrp_run_id=run.id, part_id=d.id).one()

    _set_state(d, "inactive")
    db_session.commit()
    admin = make_user(db_session, role=UserRole.ADMIN)
    review = client.get(f"/api/v1/mrp/actions/{action.id}/supply-review", headers=headers_for(admin))

    assert review.status_code == status.HTTP_409_CONFLICT, review.text
    assert review.json()["detail"] == "This part is no longer available for supply planning. Refresh MRP."


# ===========================================================================
# 5. The report: cap, cron, response shapes, tenant fan-out
# ===========================================================================


def test_the_report_is_capped_at_200_entries_with_the_exact_count(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    d = _part(db_session, "ZZ-903-TEST-D", state="inactive")
    _bom(db_session, a, [(d, 1.0)] * 250)
    _wo(db_session, a, "WO-TEST-1401", 1)

    run = _run(db_session)

    assert run.total_skipped_lines == 250
    assert len(run.skipped_lines) == MRP_SKIPPED_LINES_CAP
    # The first 200 lines in BOM order are the ones kept.
    assert [e["item_number"] for e in run.skipped_lines] == [n * 10 for n in range(1, 201)]


class _UnclosableSession:
    def __init__(self, db: Session):
        self._db = db

    def close(self) -> None:
        pass

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_the_cron_path_persists_the_report_and_a_skip_only_run_notifies_nobody(db_session: Session, monkeypatch):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    d = _part(db_session, "ZZ-903-TEST-D", state="inactive")
    _bom(db_session, a, [(d, 3.0)])
    _wo(db_session, a, "WO-TEST-1401", 5)
    make_user(db_session, role=UserRole.MANAGER)
    dispatched: List[dict] = []

    async def _fake_dispatch_direct(db, **kwargs):
        dispatched.append(kwargs)

    monkeypatch.setattr(mrp_jobs, "dispatch_direct", _fake_dispatch_direct)

    result = asyncio.run(
        mrp_jobs._run_mrp_for_company(
            db=db_session, company_id=COMPANY_A, mode=MRPAutoMode.REVIEW, planning_horizon_days=90
        )
    )

    assert result["total_actions"] == 0 and result["total_skipped_lines"] == 1
    assert isinstance(result["total_skipped_lines"], int)
    assert dispatched == []
    db_session.expire_all()
    run = db_session.get(MRPRun, result["mrp_run_id"])
    assert _skips(run) == [("WO-TEST-1401", "ZZ-903-TEST-D", "inactive", 15.0)]


_REASON = {COMPANY_A: ("deleted", 5.0), COMPANY_B: ("inactive", 5.0)}


def test_one_fan_out_reports_each_companys_own_skips(db_session: Session, monkeypatch):
    """Two companies, the same BOM shape (same part numbers), different dead parts."""
    reports = {}
    for company_id, dead in ((COMPANY_A, "ZZ-902-TEST-C"), (COMPANY_B, "ZZ-903-TEST-D")):
        a = _part(db_session, "ZZ-900-TEST-A", "manufactured", company_id=company_id)
        b = _part(db_session, "ZZ-901-TEST-B", company_id=company_id)
        c = _part(
            db_session, "ZZ-902-TEST-C", state="deleted" if dead == "ZZ-902-TEST-C" else "live", company_id=company_id
        )
        d = _part(
            db_session,
            "ZZ-903-TEST-D",
            state="inactive" if dead == "ZZ-903-TEST-D" else "live",
            company_id=company_id,
        )
        _bom(db_session, a, [(b, 1.0), (c, 1.0), (d, 1.0)], company_id=company_id)
        _wo(db_session, a, f"WO-TEST-140{company_id}", 5, company_id=company_id)
        reports[company_id] = dead
    monkeypatch.setattr(mrp_jobs, "SessionLocal", lambda: _UnclosableSession(db_session))

    async def _fake_dispatch_direct(db, **kwargs):
        return None

    monkeypatch.setattr(mrp_jobs, "dispatch_direct", _fake_dispatch_direct)

    result = asyncio.run(mrp_jobs.run_mrp_task(mode=MRPAutoMode.REVIEW))

    assert result["companies_processed"] == 2
    db_session.expire_all()
    for row in result["runs"]:
        run = db_session.get(MRPRun, row["mrp_run_id"])
        assert run.company_id == row["company_id"]
        assert _skips(run) == [(f"WO-TEST-140{run.company_id}", reports[run.company_id], *_REASON[run.company_id])]


def test_the_run_list_carries_the_count_only_and_the_detail_carries_both(
    client: TestClient, db_session: Session, world
):
    _wo(db_session, world.a, "WO-TEST-1401", 5)
    run = _run(db_session)
    headers = headers_for(make_user(db_session, role=UserRole.ADMIN))

    listed = client.get("/api/v1/mrp/runs", headers=headers)
    assert listed.status_code == status.HTTP_200_OK, listed.text
    row = next(r for r in listed.json() if r["id"] == run.id)
    assert row["total_skipped_lines"] == 3 and "skipped_lines" not in row

    latest = client.get("/api/v1/mrp/runs/latest", headers=headers).json()
    assert latest["total_skipped_lines"] == 3 and "skipped_lines" not in latest

    detail = client.get(f"/api/v1/mrp/runs/{run.id}", headers=headers).json()
    assert detail["total_skipped_lines"] == 3
    assert [(e["component_part_number"], e["reason"]) for e in detail["skipped_lines"]] == [
        ("ZZ-902-TEST-C", "deleted"),
        ("ZZ-903-TEST-D", "inactive"),
        ("ZZ-904-TEST-E", "inactive"),
    ]
    assert set(detail["skipped_lines"][0]) == {
        "kind",
        "work_order_id",
        "work_order_number",
        "bom_id",
        "bom_revision",
        "bom_item_id",
        "item_number",
        "component_part_id",
        "component_part_number",
        "reason",
        "quantity_skipped",
        "bom_level",
    }


def test_a_pre_148_run_reads_as_nothing_skipped(client: TestClient, db_session: Session):
    """A run row written before migration 148: NULL list, count 0 -> an empty list, never a 500."""
    _company(db_session, COMPANY_A)
    run = MRPRun(company_id=COMPANY_A, run_number="MRP-ZZ-TEST-001", status=MRPRunStatus.COMPLETE)
    db_session.add(run)
    db_session.commit()
    assert run.total_skipped_lines == 0 and run.skipped_lines is None
    headers = headers_for(make_user(db_session, role=UserRole.ADMIN))

    detail = client.get(f"/api/v1/mrp/runs/{run.id}", headers=headers)

    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert (detail.json()["total_skipped_lines"], detail.json()["skipped_lines"]) == (0, [])


# ===========================================================================
# 6. Predicate parity and migration 148
# ===========================================================================


def test_the_pure_reason_and_the_sql_predicate_agree_over_the_matrix(db_session: Session):
    a = _part(db_session, "ZZ-900-TEST-A", "manufactured")
    parts = [
        _part(db_session, "ZZ-901-TEST-B"),
        _part(db_session, "ZZ-902-TEST-C", state="deleted"),
        _part(db_session, "ZZ-903-TEST-D", state="inactive"),
        _part(db_session, "ZZ-904-TEST-E", state="null"),
    ]
    deleted_but_flagged_active = _part(db_session, "ZZ-905-TEST-F")
    deleted_but_flagged_active.is_deleted = True  # deleted is tested first, whatever the mask says
    db_session.commit()
    bom = _bom(db_session, a, [(p, 1.0) for p in parts + [deleted_but_flagged_active]])
    _foreign_line(db_session, bom, _part(db_session, FOREIGN_NUMBER, company_id=COMPANY_B), item_number=90)

    lines = db_session.query(BOMItem).filter(BOMItem.bom_id == bom.id).all()
    by_id = tenant_component_parts(db_session, (line.component_part_id for line in lines), COMPANY_A)
    pure = {line.id: dead_component_reason(by_id.get(line.component_part_id)) for line in lines}
    sql = {dead.bom_item_id: dead.reason for dead in dead_component_lines(db_session, bom, COMPANY_A)}

    assert {line_id: reason for line_id, reason in pure.items() if reason is not None} == sql
    assert sorted(r for r in pure.values() if r) == ["deleted", "deleted", "inactive", "inactive", "not_in_company"]
    assert sum(1 for r in pure.values() if r is None) == 1
    assert dead_component_reason(None) == "not_in_company"
    assert dead_component_reason(SimpleNamespace(is_deleted=False, is_active=True)) is None


VERSIONS = Path(__file__).parents[2] / "alembic/versions"


def _migration():
    spec = importlib.util.spec_from_file_location("m148", VERSIONS / "148_mrp_run_skipped_lines.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_148_chain_and_model_mirror():
    migration = _migration()
    assert migration.revision == "148_mrp_run_skipped_lines"
    assert migration.down_revision == "147_bom_label_normalized_unique"
    assert len(migration.revision) <= 32
    table = MRPRun.__table__
    assert table.c.total_skipped_lines.nullable is False
    assert table.c.total_skipped_lines.server_default.arg == migration.DEFAULT_TOTAL_SKIPPED_LINES == "0"
    assert table.c.skipped_lines.nullable is True
    assert isinstance(table.c.skipped_lines.type, sa.JSON)


def test_migration_148_adds_each_column_once_and_downgrades(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mrp148.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE mrp_runs (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL)"))
        connection.execute(sa.text("INSERT INTO mrp_runs (id, company_id) VALUES (1, 1)"))
        # Half-applied: one column already present, so each must be guarded on its own.
        connection.execute(sa.text("ALTER TABLE mrp_runs ADD COLUMN skipped_lines JSON"))
        migration = _migration()
        migration.op = Operations(MigrationContext.configure(connection))

        migration.upgrade()
        migration.upgrade()  # idempotent
        columns = {c["name"] for c in sa.inspect(connection).get_columns("mrp_runs")}
        assert {"total_skipped_lines", "skipped_lines"} <= columns
        assert connection.execute(sa.text("SELECT total_skipped_lines, skipped_lines FROM mrp_runs")).all() == [
            (0, None)
        ]

        migration.downgrade()
        migration.downgrade()  # idempotent
        columns = {c["name"] for c in sa.inspect(connection).get_columns("mrp_runs")}
        assert columns == {"id", "company_id"}
    engine.dispose()
