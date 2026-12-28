"""Wave 1 regression tests: DXF layer filtering/dedup, package identity hash, handoff freshness,
buy-part ignored-line warnings, and quote revision evidence snapshots."""

import io
import math
from copy import deepcopy

import ezdxf
import pytest

from app.fabrication_quote.engine import evaluate_plan
from app.fabrication_quote.ingestion import analyze_file
from app.models.audit_log import AuditLog
from app.models.fabrication_quote import FabricationQuote
from app.services.fabrication_quote_service import calculate
from app.services.quote_send_gate import (
    STALE_REVISION_DETAIL,
    quote_revision_snapshot,
    quote_send_blockers,
    stale_revision_lines,
)
from tests.api.test_fabrication_quotes import (
    BASE,
    approve,
    create,
    customer,
)
from tests.api.test_quote_line_revision_gate import _headers, _part, _quote, _user
from tests.services.test_fabrication_quote_engine import DAY, operation, part, plan


def _dxf_bytes(doc) -> bytes:
    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8")


@pytest.mark.unit
def test_dxf_layer_filter_separates_cut_candidate_from_titleblock_bends_and_duplicates():
    doc = ezdxf.new()
    doc.units = 4  # mm
    msp = doc.modelspace()
    # 100x50 mm cut outline (300 mm perimeter) + inner hole r=5 (10*pi mm) on CUT layer
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_circle((50, 25), 5, dxfattribs={"layer": "CUT"})
    # Coincident duplicate edge on CUT layer (100 mm)
    msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "CUT"})
    # Bend line (50 mm)
    msp.add_line((50, 0), (50, 50), dxfattribs={"layer": "BEND"})
    # Title block border (2000 mm) and dimension line (100 mm)
    msp.add_lwpolyline([(-20, -20), (580, -20), (580, 380), (-20, 380)], close=True, dxfattribs={"layer": "TITLEBLOCK"})
    msp.add_line((0, -10), (100, -10), dxfattribs={"layer": "DIMENSIONS"})

    result = analyze_file(_dxf_bytes(doc), "bracket.dxf")
    geom = result["geometry"]
    expected_cut = 300.0 + 10.0 * math.pi

    assert geom["measured_length_mm"] == pytest.approx(expected_cut + 100.0 + 50.0 + 2000.0 + 100.0)
    assert geom["cut_candidate_length_mm"] == pytest.approx(expected_cut)
    assert geom["etch_bend_length_mm"] == pytest.approx(50.0)
    assert geom["ignored_annotation_length_mm"] == pytest.approx(2100.0)
    assert geom["duplicate_edge_length_mm"] == pytest.approx(100.0)
    assert geom["layer_summary"]["TITLEBLOCK"]["role"] == "annotation_ignored"
    assert geom["layer_summary"]["BEND"]["role"] == "bend_etch"
    assert geom["layer_summary"]["CUT"]["role"] == "cut_candidate"
    assert "dxf_non_cut_or_duplicate_geometry_detected" in {i["code"] for i in result["issues"]}


@pytest.mark.unit
def test_buy_part_with_attached_operations_emits_non_blocking_warning():
    p = plan("2")
    p["parts"] = [part("A"), part("B", make_or_buy="buy", purchase_unit_cost="15")]
    p["bom"] = [{"id": "AB", "parent_id": "A", "child_id": "B", "quantity": "1"}]
    p["operations"] = [operation(part_id="B")]
    result = evaluate_plan(p, DAY)
    assert result["can_approve"] is True
    warnings = [i for i in result["issues"] if i["code"] == "buy_part_ignored_lines"]
    assert len(warnings) == 1
    assert warnings[0]["severity"] == "warning"


@pytest.mark.unit
def test_package_identity_hash_changes_when_attached_files_change():
    p = plan("1")
    from app.fabrication_quote.schemas import QuotePlan

    qp = QuotePlan.model_validate(p)
    c1 = calculate(qp, files=[], as_of=DAY)
    c2 = calculate(
        qp,
        files=[
            {
                "id": 1,
                "file_name": "bracket.dxf",
                "sha256": "a" * 64,
                "units_override": None,
                "analysis": {"kind": "dxf"},
            }
        ],
        as_of=DAY,
    )
    assert c1["input_hash"] == c2["input_hash"]
    assert c1["package_identity_hash"] != c2["package_identity_hash"]


@pytest.mark.api
@pytest.mark.requires_db
def test_handoff_blocks_on_engine_version_or_package_hash_drift(client, db_session, monkeypatch):
    from app.models.user import UserRole
    from tests.api.test_receiving_compliance import headers_for, make_user

    admin_headers = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=1))
    cid = customer(db_session)
    approved = approve(client, admin_headers, create(client, admin_headers, customer_id=cid))

    # Simulate engine_version drift while totals stay identical (Q-A Red Flag #5)
    row = db_session.get(FabricationQuote, approved["id"])
    tampered_calc = deepcopy(row.calculation_json)
    tampered_calc["engine_version"] = "fabrication-0.9.0-legacy"
    row.calculation_json = tampered_calc
    db_session.commit()

    resp = client.post(
        f"{BASE}/{approved['id']}/handoff",
        headers=admin_headers,
        json={"expected_revision": approved["revision"]},
    )
    assert resp.status_code == 409, resp.text


@pytest.mark.api
@pytest.mark.requires_db
def test_quote_send_records_revision_evidence_snapshot_and_detects_stale_revs(client, db_session):
    part_obj = _part(db_session, company_id=1, revision="C")
    # Quote line 1 still references older Rev B while part master is now Rev C
    quote = _quote(db_session, ["B", "N/A"], part=part_obj)

    stale = stale_revision_lines(quote)
    assert len(stale) == 1
    assert stale[0]["line_number"] == 1
    assert stale[0]["quoted_revision"] == "B"
    assert stale[0]["part_current_revision"] == "C"

    # Strict mode blocks with 409 detail; default mode allows customer-specified older rev
    strict_blocker = quote_send_blockers(quote, strict_current_revision=True)
    assert strict_blocker is not None and STALE_REVISION_DETAIL in strict_blocker
    assert quote_send_blockers(quote, strict_current_revision=False) is None

    # Sending records the immutable SHA-256 revision evidence snapshot in the audit log
    resp = client.post(f"/api/v1/quotes/{quote.id}/send", headers=_headers(_user(db_session, company_id=1)))
    assert resp.status_code == 200, resp.text

    audit_row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "quote", AuditLog.resource_id == quote.id, AuditLog.action == "STATUS_CHANGE")
        .one()
    )
    snap = audit_row.extra_data["revision_evidence_snapshot"]
    assert snap["snapshot_sha256"] == quote_revision_snapshot(quote)["snapshot_sha256"]
    assert len(snap["stale_lines"]) == 1
    assert snap["stale_lines"][0]["quoted_revision"] == "B"
    assert snap["stale_lines"][0]["part_current_revision"] == "C"
