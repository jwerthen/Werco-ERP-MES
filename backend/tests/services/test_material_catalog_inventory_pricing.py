"""Tests for live ERP inventory pricing overlay, fail-closed matching, AS9100D owned-property
exclusion, auto-pricer integration, and append-only MaterialCatalog sync/import."""

from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal

import ezdxf
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.customer import Customer
from app.models.inventory import InventoryItem, OwnershipType
from app.models.part import Part, PartType, UnitOfMeasure
from app.models.purchasing import POStatus, PurchaseOrder, PurchaseOrderLine, Vendor


def _sample_dxf_bytes() -> bytes:
    doc = ezdxf.new()
    doc.units = 4  # mm
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True, dxfattribs={"layer": "CUT"})
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _seed_catalog_sku(
    client: TestClient,
    headers: dict[str, str],
    *,
    sku_code: str,
    material_family: str,
    alloy: str,
    thickness_mm: str,
    width_mm: str = "1219.2",
    height_mm: str = "3048",
    base_unit_price: str = "200.00",
    price_unit: str = "sheet",
) -> dict:
    resp = client.post(
        "/api/v1/fabrication-quote-catalog/materials",
        headers=headers,
        json={
            "sku_code": sku_code,
            "material_family": material_family,
            "alloy": alloy,
            "form": "sheet",
            "nominal_thickness_mm": thickness_mm,
            "sheet_width_mm": width_mm,
            "sheet_height_mm": height_mm,
            "currency": "USD",
            "base_unit_price": base_unit_price,
            "alloy_surcharge": "0",
            "freight_per_unit": "0",
            "scrap_credit_pct": "0",
            "price_unit": price_unit,
            "effective_from": date.today().isoformat(),
            "is_stocked": True,
            "grain_restricted": False,
            "evidence_note": "Initial catalog distributor quote",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_inventory_pricing_waterfall_owned_property_exclusion_and_sheet_spec_match(
    client: TestClient, db_session: Session, test_company, admin_headers
):
    db = db_session
    company = test_company
    other_company = Company(name="Other Fab Co", slug="other-fab-co", is_active=True)
    db.add(other_company)
    db.flush()
    headers = admin_headers

    # Catalog SKUs:
    # 1. Exact SKU match -> weighted avg of company-owned on-hand lots (must ignore customer/quarantine/other-tenant lots)
    _seed_catalog_sku(
        client,
        headers,
        sku_code="AL-6061-063-48X120",
        material_family="aluminum",
        alloy="6061-T6",
        thickness_mm="1.6",
        base_unit_price="180.00",
    )
    # 2. Sheet-spec match -> shop SKU `16GA-48X120-304` matches catalog `SS-304-16GA-48X120` via latest committed PO
    _seed_catalog_sku(
        client,
        headers,
        sku_code="SS-304-16GA-48X120",
        material_family="stainless_steel",
        alloy="304",
        thickness_mm="1.519",
        base_unit_price="340.00",
    )
    # 3. Standard cost fallback -> `CS-A1008-14GA-48X120` matches `14GA-48X120-CRS` with Part.standard_cost
    _seed_catalog_sku(
        client,
        headers,
        sku_code="CS-A1008-14GA-48X120",
        material_family="carbon_steel",
        alloy="A1008 CRS",
        thickness_mm="1.897",
        base_unit_price="155.00",
    )
    # 4. Unmatched catalog SKU -> stays on catalog pricing
    _seed_catalog_sku(
        client,
        headers,
        sku_code="TI-6AL4V-063-36X96",
        material_family="titanium",
        alloy="Ti-6Al-4V",
        thickness_mm="1.6",
        width_mm="914.4",
        height_mm="2438.4",
        base_unit_price="1525.00",
    )

    vendor = Vendor(company_id=company.id, code="V-RYER", name="Ryerson Metal Supply", is_active=True)
    cust = Customer(company_id=company.id, name="AeroCustomer", code="CUST-A", is_active=True)
    db.add_all([vendor, cust])
    db.flush()

    # Part 1: exact SKU match with mixed company + customer-owned + quarantine lots
    p_al = Part(
        company_id=company.id,
        part_number="AL-6061-063-48X120",
        name='0.063" x 48 x 120 6061-T6 Sheet',
        part_type=PartType.RAW_MATERIAL,
        unit_of_measure=UnitOfMeasure.SHEETS,
        standard_cost=170.0,
        primary_supplier_id=vendor.id,
        is_active=True,
    )
    # Part 2: shop-convention SKU with 0 on-hand, priced from latest committed PO (draft PO ignored!)
    p_ss = Part(
        company_id=company.id,
        part_number="16GA-48X120-304",
        name="16GA x 48 x 120 304 Stainless Sheet",
        part_type=PartType.RAW_MATERIAL,
        unit_of_measure=UnitOfMeasure.SHEETS,
        standard_cost=330.0,
        is_active=True,
    )
    # Part 3: shop-convention SKU priced from standard_cost (in pounds -> price_unit='lb')
    p_crs = Part(
        company_id=company.id,
        part_number="14GA-48X120-CRS",
        name="14GA x 48 x 120 Cold Rolled Steel Sheet",
        part_type=PartType.RAW_MATERIAL,
        unit_of_measure=UnitOfMeasure.POUNDS,
        standard_cost=0.85,
        is_active=True,
    )
    # Part 4: incompatible UOM (inches) — must NOT override Ti catalog item even if SKU matched!
    p_bad_uom = Part(
        company_id=company.id,
        part_number="TI-6AL4V-063-36X96",
        name="Bad UOM Ti Entry",
        part_type=PartType.RAW_MATERIAL,
        unit_of_measure=UnitOfMeasure.INCHES,
        standard_cost=12.0,
        is_active=True,
    )
    # Part 5: unimported stocked sheet in inventory (eligible for import!)
    p_a36 = Part(
        company_id=company.id,
        part_number="0.250-48X96-A36",
        name='0.250" x 48 x 96 A36 Steel Plate',
        part_type=PartType.RAW_MATERIAL,
        unit_of_measure=UnitOfMeasure.SHEETS,
        standard_cost=240.0,
        is_active=True,
    )
    # Part 6: OTHER TENANT part — must never leak!
    p_other = Part(
        company_id=other_company.id,
        part_number="TI-6AL4V-063-36X96",
        name="Other tenant Ti sheet",
        part_type=PartType.RAW_MATERIAL,
        unit_of_measure=UnitOfMeasure.SHEETS,
        standard_cost=1.0,
        is_active=True,
    )
    db.add_all([p_al, p_ss, p_crs, p_bad_uom, p_a36, p_other])
    db.flush()

    # Lots for p_al:
    # Company available: 10 @ $130 + 5 @ $160 => weighted avg = $140.00
    # Customer-furnished: 100 @ $1.00 => MUST BE EXCLUDED (AS9100D 8.5.3)!
    # Quarantine: 50 @ $5.00 => MUST BE EXCLUDED!
    db.add_all(
        [
            InventoryItem(
                company_id=company.id,
                part_id=p_al.id,
                location="RACK-A1",
                quantity_on_hand=10.0,
                quantity_available=8.0,
                unit_cost=130.0,
                status="available",
                is_active=True,
                ownership=OwnershipType.COMPANY.value,
                po_number="PO-2026-0100",
                supplier_id=vendor.id,
                received_date=datetime(2026, 12, 10, 9, 0, 0),
            ),
            InventoryItem(
                company_id=company.id,
                part_id=p_al.id,
                location="RACK-A2",
                quantity_on_hand=5.0,
                quantity_available=5.0,
                unit_cost=160.0,
                status="available",
                is_active=True,
                ownership=OwnershipType.COMPANY.value,
                po_number="PO-2026-0115",
                supplier_id=vendor.id,
                received_date=datetime(2026, 12, 20, 9, 0, 0),
            ),
            InventoryItem(
                company_id=company.id,
                part_id=p_al.id,
                location="CUST-CAGE",
                quantity_on_hand=100.0,
                quantity_available=100.0,
                unit_cost=1.0,
                status="available",
                is_active=True,
                ownership=OwnershipType.CUSTOMER.value,
                owner_customer_id=cust.id,
            ),
            InventoryItem(
                company_id=company.id,
                part_id=p_al.id,
                location="MRB-HOLD",
                quantity_on_hand=50.0,
                quantity_available=0.0,
                unit_cost=5.0,
                status="quarantine",
                is_active=True,
                ownership=OwnershipType.COMPANY.value,
            ),
            InventoryItem(
                company_id=company.id,
                part_id=p_a36.id,
                location="PLATE-RACK-1",
                quantity_on_hand=6.0,
                quantity_available=6.0,
                unit_cost=228.5,
                status="available",
                is_active=True,
                ownership=OwnershipType.COMPANY.value,
            ),
        ]
    )

    # POs for p_ss: committed older ($290), committed newer ($305), and DRAFT ($50 - must be ignored!)
    po_old = PurchaseOrder(
        company_id=company.id,
        po_number="PO-SS-001",
        vendor_id=vendor.id,
        status=POStatus.RECEIVED,
        order_date=date(2026, 10, 1),
    )
    po_new = PurchaseOrder(
        company_id=company.id,
        po_number="PO-SS-002",
        vendor_id=vendor.id,
        status=POStatus.APPROVED,
        order_date=date(2026, 12, 15),
    )
    po_draft = PurchaseOrder(
        company_id=company.id,
        po_number="PO-SS-DRAFT",
        vendor_id=vendor.id,
        status=POStatus.DRAFT,
        order_date=date(2026, 12, 28),
    )
    db.add_all([po_old, po_new, po_draft])
    db.flush()
    db.add_all(
        [
            PurchaseOrderLine(
                company_id=company.id,
                purchase_order_id=po_old.id,
                line_number=1,
                part_id=p_ss.id,
                quantity_ordered=10.0,
                unit_price=290.0,
            ),
            PurchaseOrderLine(
                company_id=company.id,
                purchase_order_id=po_new.id,
                line_number=1,
                part_id=p_ss.id,
                quantity_ordered=4.0,
                unit_price=305.0,
            ),
            PurchaseOrderLine(
                company_id=company.id,
                purchase_order_id=po_draft.id,
                line_number=1,
                part_id=p_ss.id,
                quantity_ordered=20.0,
                unit_price=50.0,
            ),
        ]
    )
    db.commit()

    # 1. Default GET /materials uses live inventory pricing
    res = client.get("/api/v1/fabrication-quote-catalog/materials", headers=headers)
    assert res.status_code == 200, res.text
    payload = res.json()
    by_sku = {item["sku_code"]: item for item in payload["items"]}

    al = by_sku["AL-6061-063-48X120"]
    assert Decimal(al["effective_unit_cost"]) == Decimal("140")
    assert al["catalog_effective_unit_cost"] == "180"
    assert al["pricing_source"] == "inventory_on_hand"
    assert al["inventory_pricing"]["match_method"] == "exact_sku"
    assert Decimal(al["inventory_pricing"]["on_hand_qty"]) == Decimal("15")
    assert al["inventory_pricing"]["po_number"] == "PO-2026-0115"
    assert al["inventory_pricing"]["vendor_name"] == "Ryerson Metal Supply"

    ss = by_sku["SS-304-16GA-48X120"]
    assert Decimal(ss["effective_unit_cost"]) == Decimal("305")
    assert ss["pricing_source"] == "inventory_latest_po"
    assert ss["inventory_pricing"]["match_method"] == "sheet_spec"
    assert ss["inventory_pricing"]["part_number"] == "16GA-48X120-304"
    assert ss["inventory_pricing"]["po_number"] == "PO-SS-002"

    crs = by_sku["CS-A1008-14GA-48X120"]
    assert Decimal(crs["effective_unit_cost"]) == Decimal("0.85")
    assert crs["price_unit"] == "lb"
    assert crs["catalog_price_unit"] == "sheet"
    assert crs["pricing_source"] == "inventory_standard_cost"
    assert crs["inventory_pricing"]["part_number"] == "14GA-48X120-CRS"

    ti = by_sku["TI-6AL4V-063-36X96"]
    assert Decimal(ti["effective_unit_cost"]) == Decimal("1525")
    assert ti["pricing_source"] == "catalog"
    assert ti["inventory_pricing"] is None

    summary = payload["inventory_pricing_summary"]
    assert summary["enabled"] is True
    assert summary["matched_count"] == 3
    assert summary["on_hand_count"] == 1
    assert summary["latest_po_count"] == 1
    assert summary["standard_cost_count"] == 1
    assert summary["unimported_inventory_sheet_count"] == 1

    # 2. Disabling overlay returns pure catalog snapshot prices
    raw_res = client.get(
        "/api/v1/fabrication-quote-catalog/materials",
        headers=headers,
        params={"use_inventory_pricing": "false"},
    )
    assert raw_res.status_code == 200
    raw_by_sku = {item["sku_code"]: item for item in raw_res.json()["items"]}
    assert Decimal(raw_by_sku["AL-6061-063-48X120"]["effective_unit_cost"]) == Decimal("180")
    assert raw_by_sku["AL-6061-063-48X120"]["pricing_source"] == "catalog"

    # 3. Auto-pricer automatically uses live $140 inventory price instead of $180 catalog price
    q_resp = client.post(
        "/api/v1/fabrication-quotes",
        headers=headers,
        json={
            "title": "Bracket 6061-T6 1.6mm",
            "customer_id": None,
            "plan": {
                "schema_version": "1",
                "currency": "USD",
                "parts": [],
                "roots": [],
                "bom": [],
                "materials": [],
                "operations": [],
                "hardware": [],
                "assumptions": [],
                "source_reviews": [],
                "target_margin": "0.30",
            },
        },
    )
    assert q_resp.status_code == 200, q_resp.text
    quote = q_resp.json()

    up = client.post(
        f"/api/v1/fabrication-quotes/{quote['id']}/files",
        headers=headers,
        data={"expected_revision": str(quote["revision"])},
        files={"file": ("bracket-6061-1.6mm.dxf", _sample_dxf_bytes(), "application/dxf")},
    )
    assert up.status_code == 200, up.text

    preview = client.post(
        f"/api/v1/fabrication-quotes/{quote['id']}/auto-price/preview",
        headers=headers,
        json={
            "allow_guardrail_template": True,
            "default_quantity": "1",
            "material_family": "aluminum",
            "alloy": "6061-T6",
            "thickness_mm": "1.6",
            "run_nesting": True,
        },
    )
    assert preview.status_code == 200, preview.text
    p_data = preview.json()
    matched_mat = p_data["pricing_summary"]["matched_material"]
    assert matched_mat["sku_code"] == "AL-6061-063-48X120"
    assert Decimal(matched_mat["computed_sheet_price"]) == Decimal("140")
    assert matched_mat["pricing_source"] == "inventory_on_hand"
    mat_lines = p_data["proposed_plan"]["materials"]
    assert len(mat_lines) == 1
    assert Decimal(mat_lines[0]["unit_cost"]) == Decimal("140")
    assert "live ERP inventory AL-6061-063-48X120" in (mat_lines[0]["evidence"]["note"] or "")

    # 4. Sync dry_run previews updates + unimported sheet without mutating DB
    dry = client.post(
        "/api/v1/fabrication-quote-catalog/materials/sync-inventory-pricing",
        headers=headers,
        json={"import_missing_sheets": True, "dry_run": True},
    )
    assert dry.status_code == 200, dry.text
    dry_data = dry.json()
    assert dry_data["dry_run"] is True
    assert dry_data["updated_count"] == 3
    assert dry_data["imported_count"] == 1
    assert dry_data["imported_items"][0]["sku_code"] == "0.250-48X96-A36"

    # 5. Commit sync appends revision 2 for updated SKUs and imports 0.250-48X96-A36
    commit_res = client.post(
        "/api/v1/fabrication-quote-catalog/materials/sync-inventory-pricing",
        headers=headers,
        json={"import_missing_sheets": True, "dry_run": False},
    )
    assert commit_res.status_code == 200, commit_res.text
    c_data = commit_res.json()
    assert c_data["updated_count"] == 3
    assert c_data["imported_count"] == 1

    # Pure catalog snapshot now matches synced inventory prices & includes imported A36 plate
    after = client.get(
        "/api/v1/fabrication-quote-catalog/materials",
        headers=headers,
        params={"use_inventory_pricing": "false"},
    ).json()
    after_by_sku = {item["sku_code"]: item for item in after["items"]}
    assert Decimal(after_by_sku["AL-6061-063-48X120"]["effective_unit_cost"]) == Decimal("140")
    assert after_by_sku["AL-6061-063-48X120"]["revision"] == 2
    assert "0.250-48X96-A36" in after_by_sku
    assert Decimal(after_by_sku["0.250-48X96-A36"]["effective_unit_cost"]) == Decimal("228.5")
    assert after_by_sku["0.250-48X96-A36"]["form"] == "plate"

    # Re-running sync is idempotent (0 updates, 0 imports, 4 unchanged)
    repeat = client.post(
        "/api/v1/fabrication-quote-catalog/materials/sync-inventory-pricing",
        headers=headers,
        json={"import_missing_sheets": True, "dry_run": False},
    )
    assert repeat.status_code == 200
    r_data = repeat.json()
    assert r_data["updated_count"] == 0
    assert r_data["imported_count"] == 0
    assert r_data["unchanged_count"] == 4
