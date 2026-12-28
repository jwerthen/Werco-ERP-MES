"""Tests for Quoting Reconstruction PR B: L0-L3 RFQ Intake Triage, Compliance
Gates, Deterministic Auto-Draft Plan Builder, Clarification RFI Drafts, and
/api/v1/fabrication-quotes/{id}/intake-triage + /auto-draft endpoints."""

from decimal import Decimal

import pytest

from app.fabrication_quote.engine import evaluate_plan
from app.fabrication_quote.intake_triage import (
    build_auto_draft_plan,
    evaluate_intake_triage,
    is_non_cut_layer,
)
from app.fabrication_quote.schemas import Evidence, PartDefinition, QuotePlan
from app.models.fabrication_quote import (
    FabricationQuote,
    FabricationQuoteFile,
    FabricationQuoteRevision,
)
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.test_receiving_compliance import headers_for, make_user
from tests.services.test_fabrication_quote_engine import DAY

BASE = "/api/v1/fabrication-quotes"


def _dxf_file(
    file_id: int = 10,
    *,
    name: str = "bracket_flat.dxf",
    include_dim_layer: bool = True,
    units_ok: bool = True,
    extra_text: str | None = None,
) -> dict:
    contours = [
        {
            "id": "contour-1",
            "closed": True,
            "valid": True,
            "is_hole": False,
            "length_mm": 400.0,
            "area_mm2": 10000.0,
            "sources": [{"file": name, "layer": "CUT_OUTER", "entity_type": "LINE"}],
        },
        {
            "id": "contour-2",
            "closed": True,
            "valid": True,
            "is_hole": True,
            "length_mm": 62.832,
            "area_mm2": 314.16,
            "sources": [{"file": name, "layer": "CUT_HOLES", "entity_type": "CIRCLE"}],
        },
    ]
    if include_dim_layer:
        contours.append(
            {
                "id": "contour-3",
                "closed": True,
                "valid": True,
                "is_hole": False,
                "length_mm": 1200.0,
                "area_mm2": 80000.0,
                "sources": [{"file": name, "layer": "TITLE_BORDER", "entity_type": "LINE"}],
            }
        )
    issues = [
        {
            "code": "layer_roles_unreviewed",
            "severity": "warning",
            "message": "Review layers",
        }
    ]
    if not units_ok:
        issues.append(
            {
                "code": "units_required",
                "severity": "error",
                "message": "DXF units missing",
            }
        )
    observations = []
    if extra_text:
        observations.append(
            {
                "kind": "text",
                "text": extra_text,
                "source": {"file": name, "layer": "NOTES"},
            }
        )
    return {
        "id": file_id,
        "file_name": name,
        "sha256": "a" * 64,
        "analysis": {
            "kind": "dxf",
            "status": "needs_review",
            "units": {"source": "mm" if units_ok else None, "scale_to_mm": 1.0 if units_ok else None},
            "geometry": {
                "units": "mm",
                "contours": contours,
                "primitives": [],
                "measured_length_mm": sum(c["length_mm"] for c in contours),
                "bounds_mm": [0.0, 0.0, 100.0, 100.0],
                "closed_contour_count": len(contours),
                "net_candidate_area_mm2": 9685.84,
                "unsupported_entity_count": 0,
            },
            "observations": observations,
            "pages": [],
            "issues": issues,
        },
    }


def _step_assembly_file(file_id: int = 20, *, name: str = "housing_assy.step") -> dict:
    return {
        "id": file_id,
        "file_name": name,
        "sha256": "b" * 64,
        "analysis": {
            "kind": "step",
            "status": "needs_review",
            "geometry": {
                "units": "mm",
                "definitions": [
                    {
                        "id": "0:1:1:1",
                        "name": "RootAssy",
                        "is_assembly": True,
                        "valid_brep": True,
                        "solid_count": 0,
                    },
                    {
                        "id": "0:1:1:2",
                        "name": "GussetPlate",
                        "is_assembly": False,
                        "valid_brep": True,
                        "solid_count": 1,
                        "flat_pattern": {
                            "status": "candidate",
                            "thickness_mm": 3.175,
                            "area_mm2": 4500.0,
                            "cut_length_mm": 320.5,
                            "contours": [{"is_hole": False}, {"is_hole": True}],
                            "bounds_mm": [0.0, 0.0, 90.0, 50.0],
                        },
                    },
                    {
                        "id": "0:1:1:3",
                        "name": "BentChannel",
                        "is_assembly": False,
                        "valid_brep": True,
                        "solid_count": 1,
                        "bounds_mm": [0.0, 0.0, 0.0, 150.0, 60.0, 40.0],
                        "flat_pattern": {
                            "status": "unsupported",
                            "reason": "Opposite planar boundaries do not coincide after translation",
                        },
                    },
                ],
                "occurrences": [
                    {"id": "0:1:1:1", "definition_id": "0:1:1:1", "is_assembly": True},
                    {"id": "0:1:1:1/a", "definition_id": "0:1:1:2", "is_assembly": False},
                    {"id": "0:1:1:1/b", "definition_id": "0:1:1:2", "is_assembly": False},
                    {"id": "0:1:1:1/c", "definition_id": "0:1:1:3", "is_assembly": False},
                ],
                "unfold": {"status": "unsupported", "reason": "Bent solid cannot be auto-unfolded"},
            },
            "observations": [],
            "pages": [],
            "issues": [],
        },
    }


def _pdf_file(
    file_id: int = 30,
    *,
    name: str = "drawing.pdf",
    text: str = "MATERIAL: 6061-T6 ALUM",
    ocr_required: bool = False,
) -> dict:
    return {
        "id": file_id,
        "file_name": name,
        "sha256": "c" * 64,
        "analysis": {
            "kind": "pdf",
            "status": "partial" if ocr_required else "needs_review",
            "pages": [
                {
                    "page_number": 1,
                    "status": "ocr_required" if ocr_required else "native_text",
                    "text": "" if ocr_required else text,
                }
            ],
            "observations": [],
            "geometry": None,
            "issues": [],
        },
    }


# =============================================================================
# 1. Pure Engine Unit Tests (L0-L3 Triage, Auto-Draft, Clarifications)
# =============================================================================


@pytest.mark.unit
def test_non_cut_layer_detection_filters_annotations_and_keeps_cut_layers():
    assert is_non_cut_layer("DIM_LINES") is True
    assert is_non_cut_layer("TITLE_BORDER") is True
    assert is_non_cut_layer("BEND_UP") is True
    assert is_non_cut_layer("ETCH_PART_NO") is True
    assert is_non_cut_layer("0") is False
    assert is_non_cut_layer("CUT_OUTER") is False
    assert is_non_cut_layer("LASER_PROFILE") is False


@pytest.mark.unit
def test_clean_flat_dxf_triages_l0_and_filters_title_border_cut_length():
    triage = evaluate_intake_triage([_dxf_file()], QuotePlan(), quote_title="Flat Bracket")
    assert triage["triage_level"] == "L0"
    assert triage["cloud_ai_blocked"] is False
    assert triage["auto_draft_ready"] is True
    assert len(triage["geometry_candidates"]) == 1
    cand = triage["geometry_candidates"][0]
    assert cand["clean_flat_blank"] is True
    assert cand["raw_measured_length_mm"] == pytest.approx(1662.832)
    assert cand["cut_candidate_length_mm"] == pytest.approx(462.832)
    assert cand["excluded_layer_length_mm"] == pytest.approx(1200.0)
    assert cand["excluded_layers"] == ["TITLE_BORDER"]
    assert cand["candidate_pierces"] == 2


@pytest.mark.unit
def test_itar_cui_triggers_l3_hard_stop_and_blocks_cloud_ai():
    pdf = _pdf_file(
        name="defense_bracket.pdf",
        text="WARNING: TECHNICAL DATA SUBJECT TO ITAR 22 CFR 120. CUI // EXPORT CONTROLLED.",
    )
    triage = evaluate_intake_triage([_dxf_file(), pdf], QuotePlan(), quote_title="Defense Bracket")
    assert triage["triage_level"] == "L3"
    assert triage["cloud_ai_blocked"] is True
    assert triage["summary_metrics"]["hard_stop_count"] == 1
    assert triage["gates"][0]["code"] == "export_control_hard_stop"
    assert triage["review_tasks"][0]["severity"] == "hard_stop"
    rfi = triage["clarification_draft"]
    assert any(q["category"] == "compliance" and "export-control" in q["question"].lower() for q in rfi["questions"])
    assert "margin" not in rfi["plain_text_body"].lower()


@pytest.mark.unit
def test_l2_gates_detect_dfars_fai_nadcap_gdt_and_ocr_pages():
    pdf_specs = _pdf_file(
        31,
        name="aerospace_spec.pdf",
        text=(
            "DFARS 252.225-7009 SPECIALTY METALS REQUIRED. "
            "AS9102 FIRST ARTICLE INSPECTION REQUIRED. "
            "FINISH: NADCAP ANODIZE TYPE III. "
            "TRUE POSITION ±0.002 DATUM A."
        ),
    )
    pdf_scan = _pdf_file(32, name="scanned_notes.pdf", ocr_required=True)
    triage = evaluate_intake_triage([pdf_specs, pdf_scan], QuotePlan(), quote_title="Aero Housing")
    assert triage["triage_level"] == "L2"
    assert triage["cloud_ai_blocked"] is False
    codes = {g["code"] for g in triage["gates"]}
    assert {
        "dfars_specialty_metals",
        "fai_quality_flowdown",
        "special_process_nadcap",
        "gdt_tight_tolerance",
        "ocr_or_parse_incomplete",
    }.issubset(codes)
    assert triage["clarification_draft"]["question_count"] >= 5


@pytest.mark.unit
def test_auto_draft_wires_step_occurrences_flat_and_bent_parts_and_stays_unapproved():
    files = [_dxf_file(), _step_assembly_file(), _pdf_file(30, text="AS9102 FAI REQUIRED")]
    plan, summary = build_auto_draft_plan(
        QuotePlan(),
        files,
        quote_title="Mixed Assembly",
        default_quantity=Decimal("5"),
    )
    assert summary["triage_level"] == "L2"
    assert summary["parts_added"] == 4  # 1 DXF + 1 STEP parent assy + 2 STEP leaf definitions
    assert summary["bom_edges_added"] == 2
    assert summary["operations_added"] == 3  # 1 DXF laser + 1 STEP flat laser + 1 STEP bent brake review
    assert summary["assumptions_added"] >= 2  # unfold gate + FAI gate

    # Occurrence multiplicity preserved: GussetPlate occurs twice in STEP assembly
    bom_by_child = {b.child_id: b.quantity for b in plan.bom}
    gusset_id = next(p.id for p in plan.parts if p.name == "GussetPlate")
    channel_id = next(p.id for p in plan.parts if p.name == "BentChannel")
    assert bom_by_child[gusset_id] == Decimal("2")
    assert bom_by_child[channel_id] == Decimal("1")

    # Every auto-drafted item is unreviewed and approval is strictly blocked
    assert all(not p.evidence.reviewed for p in plan.parts)
    assert all(not o.evidence.reviewed for o in plan.operations)
    assert all(not a.reviewed for a in plan.assumptions)
    calc = evaluate_plan(plan, DAY)
    assert calc["can_approve"] is False
    assert calc["totals"]["total_cost"] is None

    # Idempotency under merge mode
    plan2, summary2 = build_auto_draft_plan(plan, files, quote_title="Mixed Assembly", mode="merge")
    assert summary2["parts_added"] == 0
    assert summary2["operations_added"] == 0
    assert len(plan2.parts) == len(plan.parts)


@pytest.mark.unit
def test_replace_unreviewed_preserves_human_reviewed_items():
    reviewed_part = PartDefinition(
        id="manual-reviewed-part",
        name="Estimator Reviewed Part",
        make_or_buy="make",
        costing_complete=True,
        evidence=Evidence(reviewed=True, source="Estimator check", status="validated"),
    )
    seed_plan = QuotePlan(parts=[reviewed_part])
    draft1, _ = build_auto_draft_plan(seed_plan, [_dxf_file()], mode="merge")
    assert len(draft1.parts) == 2

    # Replacing unreviewed auto-draft items must keep the human-reviewed part intact
    draft2, summary2 = build_auto_draft_plan(draft1, [_dxf_file()], mode="replace_unreviewed")
    assert any(p.id == "manual-reviewed-part" and p.evidence.reviewed for p in draft2.parts)
    assert summary2["parts_added"] == 1
    assert len(draft2.parts) == 2


# =============================================================================
# 2. FastAPI Endpoint Tests (Triage, Preview, Apply, CAS, Audit, Tenant Scope)
# =============================================================================


def _seed_quote_with_files(db, client, headers, company_id: int, user_id: int) -> int:
    resp = client.post(BASE, json={"title": "RFQ Intake Test"}, headers=headers)
    assert resp.status_code == 200
    quote_id = resp.json()["id"]

    dxf = _dxf_file(101, name="plate_10ga.dxf")
    pdf = _pdf_file(
        102,
        name="spec_sheet.pdf",
        text="ITAR CONTROLLED TECHNICAL DATA. AS9102 FAI REQUIRED.",
    )
    for rec, ctype in ((dxf, "application/dxf"), (pdf, "application/pdf")):
        db.add(
            FabricationQuoteFile(
                company_id=company_id,
                quote_id=quote_id,
                file_name=rec["file_name"],
                content_type=ctype,
                sha256=rec["sha256"],
                byte_count=128,
                content=b"synthetic-test-bytes",
                analysis_json=rec["analysis"],
                created_by=user_id,
            )
        )
    db.commit()
    return quote_id


def test_intake_triage_and_auto_draft_api_roundtrip(client, db_session):
    db = db_session
    estimator = make_user(db, role=UserRole.MANAGER, company_id=1)
    viewer = make_user(db, role=UserRole.VIEWER, company_id=1)
    other_co = make_user(db, role=UserRole.MANAGER, company_id=2)

    est_h = headers_for(estimator)
    view_h = headers_for(viewer)
    other_h = headers_for(other_co)

    quote_id = _seed_quote_with_files(db, client, est_h, 1, estimator.id)

    # 1. GET intake-triage (estimator + viewer ok, cross-tenant 404)
    r = client.get(f"{BASE}/{quote_id}/intake-triage", headers=est_h)
    assert r.status_code == 200
    body = r.json()
    assert body["triage_level"] == "L3"
    assert body["cloud_ai_blocked"] is True
    assert body["summary_metrics"]["source_file_count"] == 2
    assert body["summary_metrics"]["geometry_candidate_count"] == 1

    assert client.get(f"{BASE}/{quote_id}/intake-triage", headers=view_h).status_code == 200
    assert client.get(f"{BASE}/{quote_id}/intake-triage", headers=other_h).status_code == 404

    # 2. Preview does not mutate quote revision
    prev = client.post(
        f"{BASE}/{quote_id}/auto-draft/preview",
        json={"default_quantity": "10", "include_assumptions": True, "mode": "merge"},
        headers=est_h,
    )
    assert prev.status_code == 200
    assert prev.json()["revision"] == 1
    assert prev.json()["added_summary"]["parts_added"] == 1
    assert prev.json()["added_summary"]["operations_added"] == 1
    assert prev.json()["calculation"]["can_approve"] is False

    # 3. Read-only viewer cannot apply auto-draft (403)
    forbidden = client.post(
        f"{BASE}/{quote_id}/auto-draft",
        json={"expected_revision": 1, "default_quantity": "10"},
        headers=view_h,
    )
    assert forbidden.status_code == 403

    # 4. Stale expected_revision rejected with 409
    stale = client.post(
        f"{BASE}/{quote_id}/auto-draft",
        json={"expected_revision": 99, "default_quantity": "10"},
        headers=est_h,
    )
    assert stale.status_code == 409

    # 5. Valid apply bumps revision, records immutable auto_draft revision snapshot, keeps approval blocked
    applied = client.post(
        f"{BASE}/{quote_id}/auto-draft",
        json={"expected_revision": 1, "default_quantity": "10", "mode": "merge"},
        headers=est_h,
    )
    assert applied.status_code == 200
    payload = applied.json()
    assert payload["quote"]["revision"] == 2
    assert payload["added_summary"]["parts_added"] == 1
    assert payload["added_summary"]["operations_added"] == 1
    assert payload["quote"]["calculation"]["can_approve"] is False

    revs = (
        db.query(FabricationQuoteRevision)
        .filter(FabricationQuoteRevision.quote_id == quote_id)
        .order_by(FabricationQuoteRevision.revision.asc())
        .all()
    )
    assert [rv.action for rv in revs] == ["create", "auto_draft"]


def test_auto_draft_rolls_back_atomically_on_audit_failure(client, db_session, monkeypatch):
    db = db_session
    estimator = make_user(db, role=UserRole.MANAGER, company_id=1)
    est_h = headers_for(estimator)
    quote_id = _seed_quote_with_files(db, client, est_h, 1, estimator.id)

    def boom(*args, **kwargs):
        raise AuditWriteError("audit store unavailable")

    monkeypatch.setattr(AuditService, "log_required", boom)
    res = client.post(
        f"{BASE}/{quote_id}/auto-draft",
        json={"expected_revision": 1, "default_quantity": "4"},
        headers=est_h,
    )
    assert res.status_code == 503
    db.expire_all()
    row = db.query(FabricationQuote).filter(FabricationQuote.id == quote_id).one()
    assert row.revision == 1
    assert row.plan_json["parts"] == []
