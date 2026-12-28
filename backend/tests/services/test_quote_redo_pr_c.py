"""Tests for Quoting Reconstruction PR C: T1 True-Shape + Part-in-Hole Nesting,
Independent Geometry/Grain/Spacing/Demand Validator, Remnant Credit Economics,
and DXF/STEP Contour Auto-Feed."""

import copy
from decimal import Decimal

import pytest

from app.fabrication_quote.nesting import nest_parts, validate_nest_result
from app.fabrication_quote.nesting_autofeed import extract_nest_candidates
from app.models.fabrication_quote import FabricationQuoteFile
from app.models.user import UserRole
from tests.api.test_receiving_compliance import headers_for, make_user

BASE = "/api/v1/fabrication-quotes"

L_BRACKET = [[0, 0], [80, 0], [80, 20], [20, 20], [20, 80], [0, 80]]
FRAME_OUTER = [[0, 0], [100, 0], [100, 100], [0, 100]]
FRAME_HOLE = [[20, 20], [80, 20], [80, 80], [20, 80]]


# =============================================================================
# 1. T1 True-Shape Interlocking & Part-in-Hole Unit Tests
# =============================================================================


@pytest.mark.unit
def test_t1_interlocks_concave_l_brackets_where_t0_envelope_fails():
    base_payload = {
        "parts": [
            {
                "id": "LBRK",
                "quantity": 2,
                "material": "A36",
                "thickness_mm": 3,
                "outline": L_BRACKET,
                "allowed_rotations": [0, 180],
            }
        ],
        "stocks": [
            {
                "id": "S1",
                "quantity": 1,
                "material": "A36",
                "thickness_mm": 3,
                "width_mm": 110,
                "height_mm": 110,
                "price": "50.00",
                "currency": "USD",
            }
        ],
        "spacing_mm": 2,
        "edge_margin_mm": 2,
    }

    t0 = nest_parts({**base_payload, "solver_tier": "T0"})
    assert t0["status"] == "partial"
    assert len(t0["placements"]) == 1
    assert t0["unplaced"][0]["quantity"] == 1

    t1 = nest_parts({**base_payload, "solver_tier": "T1"})
    assert t1["status"] == "complete"
    assert t1["solver_tier"] == "T1"
    assert len(t1["placements"]) == 2
    assert t1["sheet_count"] == 1
    assert t1["validation_report"]["passed"] is True
    assert t1["validation_report"]["true_area_utilization_pct"] > t0["validation_report"]["true_area_utilization_pct"]


@pytest.mark.unit
def test_t1_part_in_hole_nests_small_blank_inside_frame_cutout():
    payload = {
        "solver_tier": "T1",
        "allow_part_in_hole": True,
        "parts": [
            {
                "id": "FRAME",
                "quantity": 1,
                "material": "304SS",
                "thickness_mm": 2,
                "outline": FRAME_OUTER,
                "holes": [FRAME_HOLE],
                "allowed_rotations": [0],
            },
            {
                "id": "GUSSET",
                "quantity": 1,
                "material": "304SS",
                "thickness_mm": 2,
                "width_mm": 40,
                "height_mm": 40,
                "allowed_rotations": [0],
            },
        ],
        "stocks": [
            {
                "id": "S1",
                "quantity": 1,
                "material": "304SS",
                "thickness_mm": 2,
                "width_mm": 110,
                "height_mm": 110,
                "price": "80.00",
                "currency": "USD",
            }
        ],
        "spacing_mm": 3,
        "edge_margin_mm": 3,
    }

    res = nest_parts(payload)
    assert res["status"] == "complete"
    assert res["sheet_count"] == 1
    assert res["validation_report"]["passed"] is True
    assert res["validation_report"]["part_in_hole_count"] == 1
    gusset = next(p for p in res["placements"] if p["part_id"] == "GUSSET")
    assert gusset["nested_in_hole"] is True

    # Disabling part-in-hole must leave GUSSET unplaced on the tight 110x110 sheet
    no_pih = nest_parts({**payload, "allow_part_in_hole": False})
    assert no_pih["status"] == "partial"
    assert no_pih["unplaced"] == [{"part_id": "GUSSET", "quantity": 1, "reason": no_pih["unplaced"][0]["reason"]}]


# =============================================================================
# 2. Independent Validator Tamper-Detection Tests
# =============================================================================


@pytest.mark.unit
def test_independent_validator_catches_spacing_rotation_demand_and_margin_violations():
    payload = {
        "solver_tier": "T1",
        "parts": [
            {
                "id": "P1",
                "quantity": 2,
                "material": "6061",
                "thickness_mm": 3,
                "width_mm": 30,
                "height_mm": 30,
                "allowed_rotations": [0, 90],
            }
        ],
        "stocks": [
            {
                "id": "S1",
                "quantity": 1,
                "material": "6061",
                "thickness_mm": 3,
                "width_mm": 100,
                "height_mm": 100,
                "price": "40.00",
                "currency": "USD",
            }
        ],
        "spacing_mm": 4,
        "edge_margin_mm": 5,
    }
    valid = nest_parts(payload)
    assert validate_nest_result(payload, valid)["passed"] is True

    # 1. Overlap / spacing tamper
    tampered_overlap = copy.deepcopy(valid)
    tampered_overlap["placements"][1]["outline_mm"] = copy.deepcopy(tampered_overlap["placements"][0]["outline_mm"])
    v1 = validate_nest_result(payload, tampered_overlap)
    assert v1["passed"] is False
    assert any(v["code"] == "spacing_violation" for v in v1["violations"])

    # 2. Disallowed grain rotation tamper
    tampered_rot = copy.deepcopy(valid)
    tampered_rot["placements"][0]["rotation_degrees"] = 45
    v2 = validate_nest_result(payload, tampered_rot)
    assert v2["passed"] is False
    assert any(v["code"] == "disallowed_rotation" for v in v2["violations"])

    # 3. Demand conservation tamper
    tampered_demand = copy.deepcopy(valid)
    tampered_demand["placements"].pop()
    v3 = validate_nest_result(payload, tampered_demand)
    assert v3["passed"] is False
    assert any(v["code"] == "demand_conservation" for v in v3["violations"])

    # 4. Edge margin / stock containment tamper
    tampered_margin = copy.deepcopy(valid)
    tampered_margin["placements"][0]["outline_mm"] = [[0, 0], [30, 0], [30, 30], [0, 30]]
    v4 = validate_nest_result(payload, tampered_margin)
    assert v4["passed"] is False
    assert any(v["code"] == "stock_containment" for v in v4["violations"])


# =============================================================================
# 3. Remnant Credit Economics Unit Test
# =============================================================================


@pytest.mark.unit
def test_remnant_drop_credit_preserves_whole_sheet_cash_and_computes_net_cost():
    payload = {
        "solver_tier": "T1",
        "parts": [
            {
                "id": "PLATE",
                "quantity": 1,
                "material": "A36",
                "thickness_mm": 6,
                "width_mm": 250,
                "height_mm": 250,
                "allowed_rotations": [0],
            }
        ],
        "stocks": [
            {
                "id": "SHEET",
                "quantity": 1,
                "material": "A36",
                "thickness_mm": 6,
                "width_mm": 1000,
                "height_mm": 1000,
                "price": "100.00",
                "currency": "USD",
            }
        ],
        "spacing_mm": 5,
        "edge_margin_mm": 10,
        "remnant_policy": {
            "enabled": True,
            "min_usable_width_mm": 300,
            "min_usable_height_mm": 300,
            "credit_rate": 0.5,
        },
    }

    res = nest_parts(payload)
    assert res["status"] == "complete"
    assert res["cost_by_currency"] == {"USD": "100.00"}
    remnant = res["sheets_used"][0]["remnant_drop_mm"]
    assert remnant is not None
    assert remnant["usable"] is True
    assert remnant["width_mm"] == pytest.approx(735.0) or remnant["height_mm"] == pytest.approx(735.0)
    credit = Decimal(res["remnant_credit_by_currency"]["USD"])
    net = Decimal(res["net_cost_by_currency"]["USD"])
    assert credit > Decimal("30")
    assert net == Decimal("100.00") - credit
    assert any(i["code"] == "remnant_credit_unreviewed" for i in res["issues"])


# =============================================================================
# 4. DXF / STEP Contour Auto-Feed & API Integration Tests
# =============================================================================


@pytest.mark.unit
def test_extract_nest_candidates_filters_non_cut_layers_and_extracts_holes():
    files = [
        {
            "id": 10,
            "file_name": "frame_cutout.dxf",
            "analysis": {
                "kind": "dxf",
                "geometry": {
                    "contours": [
                        {
                            "id": "c1",
                            "closed": True,
                            "valid": True,
                            "is_hole": False,
                            "vertices_mm": [[10, 10], [110, 10], [110, 110], [10, 110]],
                            "sources": [{"layer": "CUT"}],
                        },
                        {
                            "id": "c2",
                            "closed": True,
                            "valid": True,
                            "is_hole": True,
                            "vertices_mm": [[30, 30], [90, 30], [90, 90], [30, 90]],
                            "sources": [{"layer": "CUT"}],
                        },
                        {
                            "id": "c3",
                            "closed": True,
                            "valid": True,
                            "is_hole": False,
                            "vertices_mm": [[0, 0], [500, 0], [500, 500], [0, 500]],
                            "sources": [{"layer": "TITLE_BORDER"}],
                        },
                    ]
                },
            },
        },
        {
            "id": 11,
            "file_name": "gusset.step",
            "analysis": {
                "kind": "step",
                "geometry": {
                    "definitions": [
                        {
                            "id": "0:1:1:2",
                            "name": "GussetL",
                            "is_assembly": False,
                            "flat_pattern": {
                                "status": "candidate",
                                "thickness_mm": 3.175,
                                "outline_mm": L_BRACKET,
                                "holes_mm": [],
                            },
                        }
                    ],
                    "occurrences": [
                        {"id": "a", "definition_id": "0:1:1:2", "is_assembly": False},
                        {"id": "b", "definition_id": "0:1:1:2", "is_assembly": False},
                    ],
                },
            },
        },
    ]

    extracted = extract_nest_candidates(files)
    assert extracted["recommended_solver_tier"] == "T1"
    assert len(extracted["candidates"]) == 2
    dxf_cand = extracted["candidates"][0]
    assert dxf_cand["width_mm"] == pytest.approx(100.0)
    assert dxf_cand["has_holes"] is True
    assert len(dxf_cand["holes"]) == 1

    step_cand = extracted["candidates"][1]
    assert step_cand["part_name"] == "GussetL"
    assert step_cand["quantity"] == 2
    assert step_cand["is_concave"] is True
    assert step_cand["thickness_mm"] == pytest.approx(3.175)


def test_nest_candidates_and_validate_api_and_worker_t1_roundtrip(client, db_session):
    db = db_session
    mgr = make_user(db, role=UserRole.MANAGER, company_id=1)
    other = make_user(db, role=UserRole.MANAGER, company_id=2)
    h1 = headers_for(mgr)
    h2 = headers_for(other)

    created = client.post(BASE, json={"title": "PR C Nesting API Test"}, headers=h1)
    assert created.status_code == 200
    quote_id = created.json()["id"]

    db.add(
        FabricationQuoteFile(
            company_id=1,
            quote_id=quote_id,
            file_name="l_bracket.dxf",
            content_type="application/dxf",
            sha256="d" * 64,
            byte_count=64,
            content=b"synthetic-dxf",
            analysis_json={
                "kind": "dxf",
                "geometry": {
                    "contours": [
                        {
                            "id": "c1",
                            "closed": True,
                            "valid": True,
                            "is_hole": False,
                            "vertices_mm": L_BRACKET,
                            "sources": [{"layer": "0"}],
                        }
                    ]
                },
            },
            created_by=mgr.id,
        )
    )
    db.commit()

    # 1. GET nest-candidates (tenant-scoped)
    r = client.get(f"{BASE}/{quote_id}/nest-candidates", headers=h1)
    assert r.status_code == 200
    cands = r.json()
    assert cands["recommended_solver_tier"] == "T1"
    assert len(cands["candidates"]) == 1
    assert cands["candidates"][0]["is_concave"] is True
    assert client.get(f"{BASE}/{quote_id}/nest-candidates", headers=h2).status_code == 404

    # 2. Run T1 nest end-to-end through /nest isolated worker subprocess
    nest_input = {
        "solver_tier": "T1",
        "parts": [
            {
                "id": "L1",
                "quantity": 2,
                "material": "A36",
                "thickness_mm": 3,
                "outline": cands["candidates"][0]["outline"],
                "holes": cands["candidates"][0]["holes"],
                "allowed_rotations": [0, 180],
            }
        ],
        "stocks": [
            {
                "id": "S1",
                "quantity": 1,
                "material": "A36",
                "thickness_mm": 3,
                "width_mm": 110,
                "height_mm": 110,
                "price": "50.00",
                "currency": "USD",
            }
        ],
        "spacing_mm": 2,
        "edge_margin_mm": 2,
    }
    nest_res = client.post(f"{BASE}/nest", json=nest_input, headers=h1)
    assert nest_res.status_code == 200
    body = nest_res.json()
    assert body["status"] == "complete"
    assert body["solver_tier"] == "T1"
    assert body["validation_report"]["passed"] is True

    # 3. Independent validation endpoint confirms valid layout & rejects tampered one
    val_ok = client.post(
        f"{BASE}/{quote_id}/nest-validate",
        json={"input": nest_input, "result": body},
        headers=h1,
    )
    assert val_ok.status_code == 200
    assert val_ok.json()["passed"] is True

    bad = copy.deepcopy(body)
    bad["placements"][0]["rotation_degrees"] = 33
    val_bad = client.post(
        f"{BASE}/{quote_id}/nest-validate",
        json={"input": nest_input, "result": bad},
        headers=h1,
    )
    assert val_bad.status_code == 200
    assert val_bad.json()["passed"] is False
    assert any(v["code"] == "disallowed_rotation" for v in val_bad.json()["violations"])
