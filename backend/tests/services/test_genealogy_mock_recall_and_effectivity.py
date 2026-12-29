"""Tests for Track #3: multi-level as-built genealogy, AS9100D mock recall,
unplanned alternate BOM variance detection, cycle safety, tenant isolation,
and typed non-overlapping BOM effectivity resolution & auditing.
"""

from datetime import date, datetime

from app.models.bom import BOM, BOMItem, BOMItemType
from app.models.company import Company
from app.models.inventory import InventoryItem, InventoryTransaction, TransactionType
from app.models.part import Part, PartType
from app.models.purchasing import POReceipt, PurchaseOrder, PurchaseOrderLine, Vendor
from app.models.quality import NCRSource, NonConformanceReport
from app.models.shipping import CertificateOfConformance, Shipment, ShipmentStatus
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services.genealogy_recall_service import (
    audit_bom_effectivity,
    resolve_bom_effectivity,
    run_mock_recall,
)


def _seed_part(db, company_id: int, part_number: str, name: str, *, part_type=PartType.MANUFACTURED, is_active=True):
    part = Part(
        company_id=company_id,
        part_number=part_number,
        name=name,
        part_type=part_type,
        is_active=is_active,
    )
    db.add(part)
    db.flush()
    return part


def test_multilevel_heat_mock_recall_alternates_returns_and_isolation(client, db_session, auth_headers, test_user):
    cid = test_user.company_id

    # Parts: Raw sheet -> Subassembly -> Top-Level Assembly + Unplanned Alternate part
    raw_sheet = _seed_part(db_session, cid, "MAT-TI64-063", "Ti-6Al-4V 0.063 Sheet", part_type=PartType.RAW_MATERIAL)
    alt_sheet = _seed_part(
        db_session, cid, "MAT-AL6061-063", "6061-T6 Alternate Sheet", part_type=PartType.RAW_MATERIAL
    )
    sub_assy = _seed_part(db_session, cid, "SUB-RIB-100", "Wing Rib Subassembly")
    top_assy = _seed_part(db_session, cid, "ASY-BOX-900", "Avionics Wing Box Assembly")

    # Released BOM for sub_assy expects raw_sheet; BOM for top_assy expects sub_assy ONLY
    bom_sub = BOM(
        company_id=cid,
        part_id=sub_assy.id,
        revision="A",
        status="released",
        is_active=True,
        effective_date=datetime(2026, 1, 1, 6, 0, 0),
    )
    bom_top = BOM(
        company_id=cid,
        part_id=top_assy.id,
        revision="A",
        status="released",
        is_active=True,
        effective_date=datetime(2026, 1, 1, 6, 0, 0),
    )
    db_session.add_all([bom_sub, bom_top])
    db_session.flush()
    db_session.add_all(
        [
            BOMItem(
                company_id=cid,
                bom_id=bom_sub.id,
                component_part_id=raw_sheet.id,
                item_number=10,
                quantity=1.0,
                item_type=BOMItemType.BUY,
            ),
            BOMItem(
                company_id=cid,
                bom_id=bom_top.id,
                component_part_id=sub_assy.id,
                item_number=10,
                quantity=1.0,
                item_type=BOMItemType.MAKE,
            ),
        ]
    )
    db_session.flush()

    # Upstream Supplier + PO + Receipt with distinct mill HEAT number
    vendor = Vendor(company_id=cid, code="TIMET", name="TIMET Aerospace Titanium")
    db_session.add(vendor)
    db_session.flush()
    po = PurchaseOrder(company_id=cid, po_number="PO-2026-8801", vendor_id=vendor.id)
    db_session.add(po)
    db_session.flush()
    po_line = PurchaseOrderLine(
        company_id=cid,
        purchase_order_id=po.id,
        line_number=1,
        part_id=raw_sheet.id,
        quantity_ordered=20.0,
        unit_price=150.0,
    )
    db_session.add(po_line)
    db_session.flush()
    receipt = POReceipt(
        company_id=cid,
        receipt_number="RCV-2026-4401",
        po_line_id=po_line.id,
        quantity_received=20.0,
        lot_number="LOT-RAW-TI-01",
        heat_number="HEAT-TI64-99",
        cert_number="MTR-99881",
        received_by=test_user.id,
    )
    db_session.add(receipt)

    # Stock on hand: 8 raw sheets still in rack (quarantineable)
    db_session.add(
        InventoryItem(
            company_id=cid,
            part_id=raw_sheet.id,
            lot_number="LOT-RAW-TI-01",
            heat_lot="HEAT-TI64-99",
            location="RACK-A4",
            status="available",
            quantity_on_hand=8.0,
        )
    )

    # Tier-1 WO consumes 10 sheets from LOT-RAW-TI-01 and produces LOT-SUB-01
    wo_sub = WorkOrder(
        company_id=cid,
        work_order_number="WO-SUB-001",
        part_id=sub_assy.id,
        bom_id=bom_sub.id,
        status=WorkOrderStatus.COMPLETE,
        quantity_ordered=10.0,
        quantity_complete=10.0,
        lot_number="LOT-SUB-01",
    )
    # Tier-2 WO consumes 6 of LOT-SUB-01 (planned) + 1 of LOT-ALT-99 (unplanned alternate!) and produces LOT-TOP-01
    wo_top = WorkOrder(
        company_id=cid,
        work_order_number="WO-TOP-001",
        part_id=top_assy.id,
        bom_id=bom_top.id,
        status=WorkOrderStatus.COMPLETE,
        quantity_ordered=6.0,
        quantity_complete=6.0,
        customer_name="AeroPrime Defense",
        lot_number="LOT-TOP-01",
    )
    # A third WO issued 2 raw sheets and RETURNED all 2 -> must NOT appear in recall!
    wo_returned = WorkOrder(
        company_id=cid,
        work_order_number="WO-RET-001",
        part_id=sub_assy.id,
        bom_id=bom_sub.id,
        status=WorkOrderStatus.RELEASED,
        quantity_ordered=2.0,
    )
    db_session.add_all([wo_sub, wo_top, wo_returned])
    db_session.flush()

    db_session.add_all(
        [
            InventoryTransaction(
                company_id=cid,
                part_id=raw_sheet.id,
                transaction_type=TransactionType.ISSUE,
                quantity=-10.0,
                lot_number="LOT-RAW-TI-01",
                reference_type="work_order_backflush",
                reference_id=wo_sub.id,
                reference_number=wo_sub.work_order_number,
                created_by=test_user.id,
            ),
            InventoryTransaction(
                company_id=cid,
                part_id=sub_assy.id,
                transaction_type=TransactionType.RECEIVE,
                quantity=10.0,
                lot_number="LOT-SUB-01",
                reference_type="work_order",
                reference_id=wo_sub.id,
                reference_number=wo_sub.work_order_number,
                created_by=test_user.id,
            ),
            InventoryTransaction(
                company_id=cid,
                part_id=sub_assy.id,
                transaction_type=TransactionType.ISSUE,
                quantity=-6.0,
                lot_number="LOT-SUB-01",
                reference_type="work_order_backflush",
                reference_id=wo_top.id,
                reference_number=wo_top.work_order_number,
                created_by=test_user.id,
            ),
            InventoryTransaction(
                company_id=cid,
                part_id=alt_sheet.id,
                transaction_type=TransactionType.ISSUE,
                quantity=-1.0,
                lot_number="LOT-ALT-99",
                reference_type="work_order",
                reference_id=wo_top.id,
                reference_number=wo_top.work_order_number,
                created_by=test_user.id,
            ),
            InventoryTransaction(
                company_id=cid,
                part_id=top_assy.id,
                transaction_type=TransactionType.RECEIVE,
                quantity=6.0,
                lot_number="LOT-TOP-01",
                reference_type="work_order",
                reference_id=wo_top.id,
                reference_number=wo_top.work_order_number,
                created_by=test_user.id,
            ),
            # Fully returned on wo_returned (net == 0)
            InventoryTransaction(
                company_id=cid,
                part_id=raw_sheet.id,
                transaction_type=TransactionType.ISSUE,
                quantity=-2.0,
                lot_number="LOT-RAW-TI-01",
                reference_type="work_order_backflush",
                reference_id=wo_returned.id,
                reference_number=wo_returned.work_order_number,
                created_by=test_user.id,
            ),
            InventoryTransaction(
                company_id=cid,
                part_id=raw_sheet.id,
                transaction_type=TransactionType.RETURN,
                quantity=2.0,
                lot_number="LOT-RAW-TI-01",
                reference_type="work_order_backflush",
                reference_id=wo_returned.id,
                reference_number=wo_returned.work_order_number,
                created_by=test_user.id,
            ),
        ]
    )

    # Shipment + CoC on top-level WO
    shipment = Shipment(
        company_id=cid,
        shipment_number="SHP-2026-9901",
        work_order_id=wo_top.id,
        status=ShipmentStatus.SHIPPED,
        ship_to_name="AeroPrime Defense",
        quantity_shipped=4.0,
        ship_date=date(2026, 12, 20),
        carrier="FedEx Freight",
        tracking_number="FX-881200",
    )
    db_session.add(shipment)
    db_session.flush()
    db_session.add(
        CertificateOfConformance(
            company_id=cid,
            coc_number="COC-2026-9901",
            shipment_id=shipment.id,
            work_order_id=wo_top.id,
            part_id=top_assy.id,
            customer_name="AeroPrime Defense",
            lot_number="LOT-TOP-01",
            quantity=4.0,
        )
    )

    # NCR on wo_top
    db_session.add(
        NonConformanceReport(
            company_id=cid,
            ncr_number="NCR-2026-501",
            title="Titanium heat chemistry out of spec",
            description="Mill cert chemistry deviation on HEAT-TI64-99",
            source=NCRSource.IN_PROCESS,
            work_order_id=wo_top.id,
            lot_number="LOT-TOP-01",
        )
    )

    # Second tenant with identical heat number — MUST NOT leak
    other_co = Company(name="Other Aero Co", slug="other-aero-co", is_active=True)
    db_session.add(other_co)
    db_session.flush()
    other_part = _seed_part(db_session, other_co.id, "OTHER-TI", "Other Tenant Ti")
    db_session.add(
        InventoryItem(
            company_id=other_co.id,
            part_id=other_part.id,
            lot_number="LOT-OTHER-LEAK",
            heat_lot="HEAT-TI64-99",
            location="OTHER-BIN",
            quantity_on_hand=99.0,
        )
    )
    db_session.commit()

    # 1. Forward recall from mill heat number via HTTP API
    resp = client.get(
        "/api/v1/traceability/mock-recall",
        params={"query_type": "heat", "q": "HEAT-TI64-99", "direction": "forward", "max_depth": 6},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["query"]["seed_lots"] == ["LOT-RAW-TI-01"]
    assert set(data["affected_lots"]) == {"LOT-RAW-TI-01", "LOT-SUB-01", "LOT-TOP-01"}
    assert "LOT-OTHER-LEAK" not in data["affected_lots"]

    wo_nums = {w["work_order_number"] for w in data["affected_work_orders"]}
    assert wo_nums == {"WO-SUB-001", "WO-TOP-001"}  # WO-RET-001 excluded because fully returned!

    assert data["summary"]["max_depth_reached"] == 2
    assert data["summary"]["on_hand_quarantine_qty"] == 8.0
    assert data["summary"]["shipped_qty"] == 4.0
    assert data["summary"]["containment_ratio_pct"] == 66.7
    assert data["summary"]["affected_shipment_count"] == 1
    assert data["shipments"][0]["coc_number"] == "COC-2026-9901"
    assert data["affected_customers"] == ["AeroPrime Defense"]
    assert data["upstream_sources"][0]["supplier_name"] == "TIMET Aerospace Titanium"
    assert data["summary"]["ncr_count"] == 1
    assert data["summary"]["ncr_coverage_pct"] == 50.0

    # 2. Backward recall from finished-good lot LOT-TOP-01 flags the unplanned alternate LOT-ALT-99
    bwd = run_mock_recall(
        db_session,
        company_id=cid,
        query_type="lot",
        query_value="LOT-TOP-01",
        direction="backward",
        max_depth=6,
    )
    assert {"LOT-TOP-01", "LOT-SUB-01", "LOT-RAW-TI-01", "LOT-ALT-99"}.issubset(set(bwd["affected_lots"]))
    assert bwd["summary"]["unplanned_alternate_count"] == 1
    assert bwd["unplanned_alternates"][0]["source_lot"] == "LOT-ALT-99"
    assert bwd["unplanned_alternates"][0]["component_part_number"] == "MAT-AL6061-063"


def test_mock_recall_cycle_safety(db_session, test_user):
    cid = test_user.company_id
    part = _seed_part(db_session, cid, "REWORK-PART", "Rework Loop Part")
    wo = WorkOrder(
        company_id=cid,
        work_order_number="WO-CYC-001",
        part_id=part.id,
        status=WorkOrderStatus.IN_PROGRESS,
        quantity_ordered=1.0,
    )
    db_session.add(wo)
    db_session.flush()
    db_session.add_all(
        [
            InventoryTransaction(
                company_id=cid,
                part_id=part.id,
                transaction_type=TransactionType.ISSUE,
                quantity=-1.0,
                lot_number="LOT-LOOP-1",
                reference_type="work_order",
                reference_id=wo.id,
                reference_number=wo.work_order_number,
                created_by=test_user.id,
            ),
            InventoryTransaction(
                company_id=cid,
                part_id=part.id,
                transaction_type=TransactionType.RECEIVE,
                quantity=1.0,
                lot_number="LOT-LOOP-1",
                reference_type="work_order",
                reference_id=wo.id,
                reference_number=wo.work_order_number,
                created_by=test_user.id,
            ),
        ]
    )
    db_session.commit()

    report = run_mock_recall(
        db_session,
        company_id=cid,
        query_type="lot",
        query_value="LOT-LOOP-1",
        direction="both",
        max_depth=5,
    )
    assert report["summary"]["cycle_detected"] is True
    assert report["affected_lots"] == ["LOT-LOOP-1"]


def test_bom_effectivity_resolver_and_overlap_gap_audit(client, db_session, auth_headers, test_user):
    cid = test_user.company_id
    assy = _seed_part(db_session, cid, "ASY-EFF-100", "Effectivity Controlled Assembly")
    comp_ok = _seed_part(db_session, cid, "CMP-OK-1", "Active Bracket", is_active=True)
    comp_dead = _seed_part(db_session, cid, "CMP-OLD-2", "Obsolete Fastener", is_active=False)

    # Rev A: Jan 1 .. Jun 1 (released, inactive)
    bom_a = BOM(
        company_id=cid,
        part_id=assy.id,
        revision="A",
        status="released",
        is_active=False,
        effective_date=datetime(2026, 1, 1, 6, 0, 0),
        obsolete_date=datetime(2026, 6, 1, 6, 0, 0),
    )
    # Rev B: May 15 .. open (released, active) -> OVERLAPS Rev A between May 15 and Jun 1!
    bom_b = BOM(
        company_id=cid,
        part_id=assy.id,
        revision="B",
        status="released",
        is_active=True,
        effective_date=datetime(2026, 5, 15, 6, 0, 0),
        obsolete_date=None,
    )
    # Rev C: inverted dates (draft)
    bom_c = BOM(
        company_id=cid,
        part_id=assy.id,
        revision="C",
        status="draft",
        is_active=False,
        effective_date=datetime(2026, 9, 1, 6, 0, 0),
        obsolete_date=datetime(2026, 8, 1, 6, 0, 0),
    )
    db_session.add_all([bom_a, bom_b, bom_c])
    db_session.flush()
    db_session.add_all(
        [
            BOMItem(
                company_id=cid,
                bom_id=bom_a.id,
                component_part_id=comp_ok.id,
                item_number=10,
                quantity=2.0,
                item_type=BOMItemType.MAKE,
            ),
            BOMItem(
                company_id=cid,
                bom_id=bom_b.id,
                component_part_id=comp_dead.id,
                item_number=10,
                quantity=2.0,
                item_type=BOMItemType.BUY,
            ),
        ]
    )
    db_session.commit()

    # Resolve on March 10 -> uniquely Rev A
    r_march = client.get(
        f"/api/v1/bom/part/{assy.id}/resolve-effectivity",
        params={"as_of": "2026-03-10"},
        headers=auth_headers,
    )
    assert r_march.status_code == 200
    assert r_march.json()["resolved"]["revision"] == "A"
    assert r_march.json()["overlap_conflict"] is False

    # Resolve on May 20 -> overlap conflict between Rev A and Rev B (active Rev B wins deterministically)
    r_may = resolve_bom_effectivity(db_session, company_id=cid, part_id=assy.id, as_of_date=date(2026, 5, 20))
    assert r_may["overlap_conflict"] is True
    assert r_may["matching_bom_count"] == 2
    assert r_may["resolved"]["revision"] == "B"

    # Full effectivity audit via HTTP API catches overlap, inverted dates, and inactive component
    r_audit = client.get(f"/api/v1/bom/part/{assy.id}/effectivity-audit", headers=auth_headers)
    assert r_audit.status_code == 200
    audit = r_audit.json()
    codes = {i["code"] for i in audit["issues"]}
    assert "overlapping_effectivity_window" in codes
    assert "inverted_effectivity_window" in codes
    assert "inactive_bom_component" in codes
    assert audit["has_blocking_errors"] is True
    assert audit["is_clean"] is False

    # Sanity check direct service call parity
    svc_audit = audit_bom_effectivity(db_session, company_id=cid, part_id=assy.id)
    assert svc_audit["error_count"] == 2
    assert svc_audit["warning_count"] == 1
