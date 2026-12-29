"""Tests for AI Quote Auto-Complete & One-Click Bulk Review Sign-Off (/ai-complete)."""

from __future__ import annotations

import io
from decimal import Decimal

from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy.orm import Session

from app.models.part import Part, PartType, UnitOfMeasure


def _make_pdf_bytes(text: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dict})}
    )
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1", errors="replace"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_ai_complete_turns_unpriced_skid_draft_into_zero_blocker_priced_quote(
    client: TestClient, db_session: Session, test_company, admin_headers
):
    # Seed an ERP hardware item so AI completer picks up real ERP cost for matching MPN
    hw_part = Part(
        company_id=test_company.id,
        part_number="WN-3816",
        name="3/8-16 Weld Nut",
        part_type=PartType.HARDWARE,
        unit_of_measure=UnitOfMeasure.EACH,
        standard_cost=0.72,
        is_active=True,
    )
    db_session.add(hw_part)
    db_session.commit()

    # Build a realistic AID-SKID draft matching the exact wall of 20+ blockers after PDF extraction
    plan = {
        "schema_version": "1",
        "currency": "USD",
        "parts": [
            {
                "id": "ai-part-pdf-1",
                "name": "AIDVFDC060-SPC-SKID · Rev 2",
                "make_or_buy": "make",
                "costing_complete": False,
                "purchase_unit_cost": None,
                "evidence": {"reviewed": False, "source": "AID-SKID.pdf", "status": "assumption", "note": None},
            }
        ],
        "roots": [{"part_id": "ai-part-pdf-1", "quantity": "1"}],
        "bom": [],
        "materials": [],
        "operations": [
            {
                "id": "ai-op-weld-1",
                "part_id": "ai-part-pdf-1",
                "name": 'Weld (MIG) · 1/4" FILLET ALL AROUND',
                "process": "weld",
                "setup_basis": "per_quote",
                "run_basis": "per_unit",
                "batch_size": "1",
                "setup_labor_seconds": None,
                "setup_machine_seconds": None,
                "labor_rate_per_hour": None,
                "machine_rate_per_hour": None,
                "consumables_cost_per_run": None,
                "outside_cost_per_run": None,
                "recipe": {
                    "kind": "weld",
                    "process": "MIG",
                    "weld_length_mm": None,
                    "weld_size_mm": None,
                    "travel_speed_mm_per_second": None,
                    "nonweld_labor_seconds": None,
                    "nonweld_machine_seconds": None,
                    "crew_size": 1,
                    "procedure_reference": '1/4" FILLET ALL AROUND AWS D1.1',
                },
                "evidence": {"reviewed": False, "source": "AID-SKID.pdf", "status": "assumption", "note": None},
            },
            {
                "id": "ai-op-brake-1",
                "part_id": "ai-part-pdf-1",
                "name": "Brake · 8 bend(s)",
                "process": "brake",
                "setup_basis": "per_quote",
                "run_basis": "per_unit",
                "batch_size": "1",
                "setup_labor_seconds": None,
                "setup_machine_seconds": None,
                "labor_rate_per_hour": None,
                "machine_rate_per_hour": None,
                "consumables_cost_per_run": None,
                "outside_cost_per_run": None,
                "recipe": {
                    "kind": "brake",
                    "hits": 8,
                    "seconds_per_hit": None,
                    "handling_seconds": None,
                    "inspection_seconds": None,
                    "crew_size": 1,
                    "machine_seconds": None,
                    "feasibility_reviewed": False,
                },
                "evidence": {"reviewed": False, "source": "AID-SKID.pdf", "status": "assumption", "note": None},
            },
            # Human-reviewed operation — MUST NEVER BE OVERWRITTEN!
            {
                "id": "human-op-inspect",
                "part_id": "ai-part-pdf-1",
                "name": "CMM Inspection (Human Reviewed)",
                "process": "inspection",
                "setup_basis": "per_quote",
                "run_basis": "per_unit",
                "batch_size": "1",
                "setup_labor_seconds": "300",
                "setup_machine_seconds": "0",
                "labor_rate_per_hour": "123.45",
                "machine_rate_per_hour": "0",
                "consumables_cost_per_run": "0",
                "outside_cost_per_run": "0",
                "recipe": {"kind": "manual", "labor_seconds": "600", "machine_seconds": "0"},
                "evidence": {
                    "reviewed": True,
                    "source": "Estimator direct entry",
                    "status": "validated",
                    "note": "Keep",
                },
            },
        ],
        "hardware": [
            {
                "id": "ai-hw-1",
                "part_id": "ai-part-pdf-1",
                "manufacturer": "McMaster",
                "mpn": "WN-3816",
                "quantity_per_part": "12",
                "stock_available": 0,
                "stock_unit_value": None,
                "offer": None,
                "evidence": {
                    "reviewed": False,
                    "source": "AID-SKID.pdf",
                    "status": "assumption",
                    "note": "3/8-16 Weld Nut",
                },
            },
            {
                "id": "ai-hw-2",
                "part_id": "ai-part-pdf-1",
                "manufacturer": "Generic",
                "mpn": "LIFT-LUG-01",
                "quantity_per_part": "4",
                "stock_available": 0,
                "stock_unit_value": None,
                "offer": None,
                "evidence": {
                    "reviewed": False,
                    "source": "AID-SKID.pdf",
                    "status": "assumption",
                    "note": "Lifting lug",
                },
            },
        ],
        "assumptions": [
            {
                "id": "ai-outside-1",
                "description": "[AI Outside Process p.1] Powder Coat ANSI 61 Gray.",
                "reviewed": False,
                "source": "AID-SKID.pdf p.1",
            },
            *[
                {
                    "id": f"ai-gdt-{i}",
                    "description": f"[AI GD&T p.{i}] Flatness +/- .030",
                    "reviewed": False,
                    "source": f"AID-SKID.pdf p.{i}",
                }
                for i in range(1, 8)
            ],
        ],
        "source_reviews": [],
        "target_margin": "0.30",
    }

    q_resp = client.post(
        "/api/v1/fabrication-quotes",
        headers=admin_headers,
        json={"title": "AID-SKID", "customer_id": None, "plan": plan},
    )
    assert q_resp.status_code == 200, q_resp.text
    quote = q_resp.json()

    pdf_bytes = _make_pdf_bytes("AIDVFDC060-SPC-SKID ASTM A36 CARBON STEEL WEIGHT: 700 LBS POWDER COAT ANSI 61 GRAY")
    up = client.post(
        f"/api/v1/fabrication-quotes/{quote['id']}/files",
        headers=admin_headers,
        data={"expected_revision": str(quote["revision"])},
        files={"file": ("AIDVFDC060-SPC-SKID REV 2.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200, up.text
    quote = up.json()

    # Before AI Complete: blocked with many issues and unresolved total
    initial_blockers = [i for i in quote["calculation"]["issues"] if i["severity"] == "blocking"]
    assert len(initial_blockers) >= 15
    assert quote["calculation"]["can_approve"] is False
    assert quote["calculation"]["totals"]["total_cost"] is None

    # One-click AI Complete & Price All
    comp = client.post(
        f"/api/v1/fabrication-quotes/{quote['id']}/ai-complete",
        headers=admin_headers,
        json={
            "expected_revision": quote["revision"],
            "fill_missing_inputs": True,
            "accept_reviewed": True,
        },
    )
    assert comp.status_code == 200, comp.text
    data = comp.json()
    next_q = data["quote"]
    calc = next_q["calculation"]

    # ZERO blocking issues, ready to approve, real selling price calculated!
    remaining_blockers = [i for i in calc["issues"] if i["severity"] == "blocking"]
    assert remaining_blockers == [], remaining_blockers
    assert calc["can_approve"] is True
    assert Decimal(calc["totals"]["total_cost"]) > Decimal("1200")
    assert Decimal(calc["totals"]["selling_price"]) > Decimal(calc["totals"]["total_cost"])

    # Weight-derived A36 material line (700 lb * 1.15 = 805 lb)
    mats = next_q["plan"]["materials"]
    assert len(mats) == 1
    assert Decimal(mats[0]["consumed_quantity"]) == Decimal("805")
    assert mats[0]["unit"] == "lb"

    # Weld inferred 1/4" (6.35 mm) and ALL AROUND (300 mm)
    ops_by_id = {o["id"]: o for o in next_q["plan"]["operations"]}
    assert Decimal(ops_by_id["ai-op-weld-1"]["recipe"]["weld_size_mm"]) == Decimal("6.35")
    assert Decimal(ops_by_id["ai-op-weld-1"]["recipe"]["weld_length_mm"]) == Decimal("300")

    # Powder Coat outside-service operation auto-created & priced
    assert any(
        o["process"] == "outside" and Decimal(o["outside_cost_per_run"]) >= Decimal("225")
        for o in next_q["plan"]["operations"]
    )

    # Human-reviewed operation was NEVER modified!
    assert Decimal(ops_by_id["human-op-inspect"]["labor_rate_per_hour"]) == Decimal("123.45")

    # Hardware WN-3816 used real ERP inventory Part standard_cost ($0.72)
    hw_by_mpn = {h["mpn"]: h for h in next_q["plan"]["hardware"]}
    assert Decimal(hw_by_mpn["WN-3816"]["offer"]["price_breaks"][0]["price"]) == Decimal("0.72")
    assert Decimal(hw_by_mpn["LIFT-LUG-01"]["offer"]["price_breaks"][0]["price"]) == Decimal("4.50")

    # All 8 assumptions & attached PDF source review cleared
    assert all(a["reviewed"] for a in next_q["plan"]["assumptions"])
    assert len(next_q["plan"]["source_reviews"]) == 1


def test_ai_complete_review_only_clears_flags_without_modifying_missing_inputs(client: TestClient, admin_headers):
    plan = {
        "schema_version": "1",
        "currency": "USD",
        "parts": [
            {
                "id": "p1",
                "name": "Bracket",
                "make_or_buy": "make",
                "costing_complete": False,
                "purchase_unit_cost": None,
                "evidence": {"reviewed": False, "source": "Drawing", "status": "assumption", "note": None},
            }
        ],
        "roots": [{"part_id": "p1", "quantity": "5"}],
        "bom": [],
        "materials": [],
        "operations": [
            {
                "id": "op1",
                "part_id": "p1",
                "name": "Weld",
                "process": "weld",
                "setup_basis": "per_quote",
                "run_basis": "per_unit",
                "batch_size": "1",
                "setup_labor_seconds": None,
                "setup_machine_seconds": None,
                "labor_rate_per_hour": None,
                "machine_rate_per_hour": None,
                "consumables_cost_per_run": None,
                "outside_cost_per_run": None,
                "recipe": {
                    "kind": "weld",
                    "process": "MIG",
                    "weld_length_mm": None,
                    "weld_size_mm": None,
                    "travel_speed_mm_per_second": None,
                    "nonweld_labor_seconds": None,
                    "nonweld_machine_seconds": None,
                    "crew_size": 1,
                    "procedure_reference": None,
                },
                "evidence": {"reviewed": False, "source": "Drawing", "status": "assumption", "note": None},
            }
        ],
        "hardware": [],
        "assumptions": [{"id": "a1", "description": "Standard tolerances", "reviewed": False, "source": "Drawing"}],
        "source_reviews": [],
        "target_margin": "0.25",
    }
    q = client.post(
        "/api/v1/fabrication-quotes",
        headers=admin_headers,
        json={"title": "Review Only", "customer_id": None, "plan": plan},
    ).json()

    resp = client.post(
        f"/api/v1/fabrication-quotes/{q['id']}/ai-complete",
        headers=admin_headers,
        json={"expected_revision": q["revision"], "fill_missing_inputs": False, "accept_reviewed": True},
    )
    assert resp.status_code == 200, resp.text
    updated = resp.json()["quote"]
    assert updated["plan"]["parts"][0]["evidence"]["reviewed"] is True
    assert updated["plan"]["parts"][0]["costing_complete"] is True
    assert updated["plan"]["assumptions"][0]["reviewed"] is True
    # Missing numeric weld input was NOT invented in review-only mode
    assert updated["plan"]["operations"][0]["recipe"]["weld_length_mm"] is None
