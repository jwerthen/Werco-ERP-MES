"""Comprehensive unit and API tests for Quoting Redo PR E:
Auto-Price Wiring (RateBook + MaterialCatalog + T0/T1 Nesting -> Priced Draft).
"""

from __future__ import annotations

import io
import math
from datetime import date
from decimal import Decimal

import ezdxf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.fabrication_quote.auto_pricer import (
    apply_rate_book_and_materials,
    infer_material_spec_from_files,
    resolve_laser_speed,
    select_material_catalog_item,
    sheet_price_from_catalog_item,
)
from app.fabrication_quote.schemas import (
    BrakeRecipe,
    Evidence,
    LaserCutClass,
    LaserRecipe,
    OperationLine,
    PartDefinition,
    QuotePlan,
    RootDemand,
    WeldRecipe,
)
from app.models.user import UserRole
from app.services.fabrication_quote_catalog_service import industry_guardrail_rate_book_template
from tests.api.kiosk_test_helpers import make_user, user_headers


def _sample_dxf_bytes() -> bytes:
    """Valid 200x100 mm closed rectangular DXF in mm with one 40x40 inner cutout + DIM line."""
    doc = ezdxf.new()
    doc.units = 4  # mm
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_lwpolyline([(30, 30), (70, 30), (70, 70), (30, 70)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_line((0, 120), (200, 120), dxfattribs={"layer": "DIM"})
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# Pure domain unit tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_infer_material_spec_from_text_and_gauges():
    files = [
        {
            "id": 1,
            "file_name": "bracket-6061-T6-14GA.dxf",
            "analysis": {"kind": "dxf", "pages": [], "observations": []},
        }
    ]
    inferred = infer_material_spec_from_files(files, quote_title="Aerospace Bracket")
    assert inferred["material_family"] == "aluminum"
    assert inferred["alloy"] == "6061-T6"
    assert inferred["thickness_mm"] == "1.628"

    files_in = [
        {
            "id": 2,
            "file_name": "plate.pdf",
            "analysis": {
                "kind": "pdf",
                "pages": [{"page_number": 1, "text": 'MATL: 304L STAINLESS 0.125" THK'}],
                "observations": [],
            },
        }
    ]
    inferred_ss = infer_material_spec_from_files(files_in)
    assert inferred_ss["material_family"] == "stainless_steel"
    assert inferred_ss["alloy"] == "304L"
    assert Decimal(inferred_ss["thickness_mm"]) == Decimal("3.175")


@pytest.mark.unit
def test_resolve_laser_speed_exact_log_linear_and_extrapolated():
    template = industry_guardrail_rate_book_template()
    speeds = template["rates"]["laser_speeds"]

    exact = resolve_laser_speed(speeds, material_family="aluminum", thickness_mm=Decimal("1.6"))
    assert exact["mode"] == "exact"
    assert exact["speed_mm_per_second"] == Decimal("150")

    geo_t = Decimal(str(round(math.sqrt(1.6 * 3.175), 4)))
    interp = resolve_laser_speed(speeds, material_family="aluminum", thickness_mm=geo_t)
    assert interp["mode"] == "log_linear_interpolated"
    expected_v = math.sqrt(150.0 * 85.0)
    assert abs(float(interp["speed_mm_per_second"]) - expected_v) < 0.25

    extrap = resolve_laser_speed(speeds, material_family="aluminum", thickness_mm=Decimal("12.0"))
    assert extrap["mode"] == "extrapolated"
    assert extrap["speed_mm_per_second"] == Decimal("85")


@pytest.mark.unit
def test_sheet_price_unit_conversions_and_selection():
    item_lb = {
        "key": "mat-1",
        "revision": 1,
        "sku_code": "AL-6061-125-48X120",
        "material_family": "aluminum",
        "alloy": "6061-T6",
        "form": "sheet",
        "nominal_thickness_mm": "3.175",
        "sheet_width_mm": "1219.2",
        "sheet_height_mm": "3048",
        "density_kg_m3": "2700",
        "currency": "USD",
        "effective_unit_cost": "4.00",
        "price_unit": "lb",
        "is_effective": True,
        "is_stocked": True,
        "grain_restricted": False,
    }
    price = sheet_price_from_catalog_item(item_lb)
    assert price is not None
    assert Decimal("270") < price < Decimal("295")

    item_small = dict(
        item_lb,
        sku_code="SMALL-SHEET",
        sheet_width_mm="100",
        sheet_height_mm="100",
        effective_unit_cost="5.00",
        price_unit="sheet",
    )
    best, warnings = select_material_catalog_item(
        [item_small, item_lb],
        currency="USD",
        material_family="aluminum",
        alloy="6061-T6",
        thickness_mm=Decimal("3.175"),
        min_part_width_mm=200.0,
        min_part_height_mm=100.0,
    )
    assert best is not None
    assert best["sku_code"] == "AL-6061-125-48X120"
    assert not warnings


@pytest.mark.unit
def test_apply_preserves_reviewed_operations_and_tags_provenance():
    reviewed_op = OperationLine(
        id="op-human",
        part_id="p1",
        name="Human Reviewed Laser",
        process="laser",
        setup_labor_seconds=Decimal("100"),
        setup_machine_seconds=Decimal("100"),
        labor_rate_per_hour=Decimal("99"),
        machine_rate_per_hour=Decimal("250"),
        consumables_cost_per_run=Decimal("1"),
        outside_cost_per_run=Decimal("0"),
        recipe=LaserRecipe(
            kind="laser",
            cuts=[
                LaserCutClass(
                    cut_length_mm=Decimal("500"),
                    speed_mm_per_second=Decimal("80"),
                    pierces=2,
                    pierce_seconds=Decimal("0.5"),
                )
            ],
            noncut_machine_seconds=Decimal("10"),
            labor_seconds=Decimal("45"),
            speed_includes_dynamics=True,
        ),
        evidence=Evidence(reviewed=True, source="Shop time study", status="validated"),
    )
    unreviewed_brake = OperationLine(
        id="op-brake",
        part_id="p1",
        name="Brake",
        process="brake",
        recipe=BrakeRecipe(kind="brake", hits=4),
        evidence=Evidence(reviewed=False, source="Draft", status="assumption"),
    )
    unreviewed_weld = OperationLine(
        id="op-weld",
        part_id="p1",
        name="TIG Weld",
        process="weld",
        recipe=WeldRecipe(kind="weld", process="TIG", weld_length_mm=Decimal("150"), weld_size_mm=Decimal("3")),
        evidence=Evidence(reviewed=False, source="Draft", status="assumption"),
    )
    plan = QuotePlan(
        parts=[PartDefinition(id="p1", name="Bracket")],
        roots=[RootDemand(part_id="p1", quantity=Decimal("10"))],
        operations=[reviewed_op, unreviewed_brake, unreviewed_weld],
    )
    rb = industry_guardrail_rate_book_template()
    updated, summary = apply_rate_book_and_materials(
        plan,
        rate_book=rb,
        material_item=None,
        files=[],
        inferred_spec={"material_family": "aluminum", "alloy": "6061-T6", "thickness_mm_decimal": Decimal("1.6")},
        mode="replace_unreviewed",
    )

    assert summary["operations_skipped_reviewed"] == 1
    assert summary["operations_priced"] == 2
    by_id = {o.id: o for o in updated.operations}
    assert by_id["op-human"].labor_rate_per_hour == Decimal("99")
    assert by_id["op-human"].evidence.reviewed is True
    assert by_id["op-brake"].recipe.seconds_per_hit == Decimal("8.5")
    assert by_id["op-brake"].recipe.feasibility_reviewed is False
    assert by_id["op-brake"].evidence.reviewed is False
    assert by_id["op-brake"].evidence.provenance.origin == "uncalibrated_guardrail"
    assert by_id["op-weld"].recipe.arc_on_factor == Decimal("0.35")
    assert by_id["op-weld"].recipe.fitup_seconds == Decimal("180")


# ---------------------------------------------------------------------------
# End-to-end API tests
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_auto_price_guardrail_enforcement_and_full_dxf_nest_flow(client: TestClient, db_session: Session):
    user = make_user(db_session, role=UserRole.ADMIN, first_name="Est", last_name="Pricer")
    headers = user_headers(user)

    # 1. Create empty draft quote & attach DXF with 6061-T6 1.6mm naming
    created = client.post(
        "/api/v1/fabrication-quotes",
        json={"title": "Bracket 6061-T6 1.6mm RFQ", "plan": {"currency": "USD", "target_margin": "0.25"}},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    quote = created.json()
    qid = quote["id"]

    uploaded = client.post(
        f"/api/v1/fabrication-quotes/{qid}/files",
        data={"expected_revision": str(quote["revision"])},
        files={"file": ("bracket-6061-T6-1.6mm.dxf", _sample_dxf_bytes(), "application/dxf")},
        headers=headers,
    )
    assert uploaded.status_code == 200, uploaded.text
    rev = uploaded.json()["revision"]

    # 2. Without saved RateBook: allow_guardrail_template=False -> 422
    denied = client.post(
        f"/api/v1/fabrication-quotes/{qid}/auto-price/preview",
        json={"allow_guardrail_template": False},
        headers=headers,
    )
    assert denied.status_code == 422

    # 3. With allow_guardrail_template=True -> returns working P50/P80 preview with guardrail warning
    guard_prev = client.post(
        f"/api/v1/fabrication-quotes/{qid}/auto-price/preview",
        json={"allow_guardrail_template": True, "default_quantity": "10"},
        headers=headers,
    )
    assert guard_prev.status_code == 200, guard_prev.text
    gp_body = guard_prev.json()
    assert gp_body["pricing_summary"]["rate_book"]["is_guardrail_template"] is True
    assert gp_body["pricing_summary"]["operations_priced"] == 1
    assert gp_body["calculation"]["can_approve"] is False
    assert Decimal(gp_body["calculation"]["partial_estimate"]["p50_total_cost"]) > 0
    assert Decimal(gp_body["calculation"]["partial_estimate"]["p80_total_cost"]) > Decimal(
        gp_body["calculation"]["partial_estimate"]["p50_total_cost"]
    )

    # 4. Save an active shop-reviewed RateBook and a stocked MaterialCatalog sheet
    template = industry_guardrail_rate_book_template()
    rb_resp = client.post(
        "/api/v1/fabrication-quote-catalog/rate-books",
        json={
            "name": "Werco 2026 Sheet Metal Rates",
            "currency": "USD",
            "effective_from": date.today().isoformat(),
            "calibration_status": "shop_reviewed",
            "rates": template["rates"],
            "evidence_note": "Shop reviewed rates for PR E test",
        },
        headers=headers,
    )
    assert rb_resp.status_code == 200, rb_resp.text
    rb_saved = rb_resp.json()

    mat_resp = client.post(
        "/api/v1/fabrication-quote-catalog/materials",
        json={
            "sku_code": "AL-6061-063-48X120",
            "material_family": "aluminum",
            "alloy": "6061-T6",
            "form": "sheet",
            "gauge_label": "16 GA / .063",
            "nominal_thickness_mm": "1.6",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "currency": "USD",
            "base_unit_price": "145.00",
            "alloy_surcharge": "10.00",
            "freight_per_unit": "5.00",
            "scrap_credit_pct": "0.10",
            "price_unit": "sheet",
            "effective_from": date.today().isoformat(),
            "is_stocked": True,
            "grain_restricted": False,
            "evidence_note": "Distributor sheet price",
        },
        headers=headers,
    )
    assert mat_resp.status_code == 200, mat_resp.text

    # 5. Apply end-to-end auto-price (auto-draft + RateBook + MaterialCatalog + T1 true-shape nest)
    applied = client.post(
        f"/api/v1/fabrication-quotes/{qid}/auto-price",
        json={
            "expected_revision": rev,
            "run_auto_draft": True,
            "default_quantity": "10",
            "run_nesting": True,
            "solver_tier": "auto",
            "remnant_credit_enabled": True,
        },
        headers=headers,
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    ps = body["pricing_summary"]
    calc = body["quote"]["calculation"]

    assert ps["rate_book"]["key"] == rb_saved["key"]
    assert ps["rate_book"]["calibration_status"] == "shop_reviewed"
    assert ps["matched_material"]["sku_code"] == "AL-6061-063-48X120"
    assert ps["material_allocation_mode"] == "nested_sheet"
    assert ps["nest_summary"]["status"] == "complete"
    assert ps["nest_summary"]["sheet_count"] == 1
    assert ps["nest_summary"]["nest_file_id"] is not None
    assert ps["nest_summary"]["gross_cost"] == "160"

    assert calc["totals"]["material_cost"] == "160.000000"
    assert Decimal(calc["totals"]["total_cost"]) > Decimal("160")
    assert Decimal(calc["totals"]["selling_price"]) > Decimal(calc["totals"]["total_cost"])
    assert calc["can_approve"] is False
    issue_codes = {i["code"] for i in calc["issues"]}
    assert "nest_cost_allocation" not in issue_codes
    assert "stale_nest_quantity" not in issue_codes
    assert "review_required" in issue_codes

    # 6. Stale expected_revision is rejected with 409
    stale = client.post(
        f"/api/v1/fabrication-quotes/{qid}/auto-price",
        json={"expected_revision": rev, "default_quantity": "10"},
        headers=headers,
    )
    assert stale.status_code == 409

    # 7. Revision history records action='auto_price'
    revs = client.get(f"/api/v1/fabrication-quotes/{qid}/revisions", headers=headers)
    assert revs.status_code == 200
    assert revs.json()["items"][0]["action"] == "auto_price"
