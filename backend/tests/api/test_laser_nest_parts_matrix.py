"""PR 6a backend test matrix: matcher, writes, ledger and carry rows the core file does not cover.

Builds on the fixtures in ``tests/api/test_laser_nest_parts.py`` (same fictitious unit
ZZ-100-TEST-A, parts TU-1000-*, CNC 99001; every PDF built in-test with reportlab).

Rows of the brief's Tests section held here:
* matcher -- zero / several unit drawing prefixes, a planner's unit pick, splice pieces named
  only by their ``27-n`` find number, customer-supplied flag, deleted component and deleted
  unit, different Totals across two nests of one job, the unit count check skipped when blank;
* writes -- tenant isolation on import (work order, unit) and on the match read, RBAC on the
  match read, a confirmation's REQUIRED audit row, a reader failure never failing an import or
  a preview, a token import with no confirmation still working;
* ledger -- a re-import over proposals only writes no ledger row, a re-import over a confirmed
  link by a person is allowed, the document-delete route refuses a nest PDF the ledger names;
* carry -- a deleted part is skipped (unmatched) and reported, a token-built duplicate lands
  confirmations as proposals, a lost required audit on a carried confirmation rolls the
  duplicate back (503), a template use carries an unchanged confirmation, a template nest
  replace clears the captured confirmations.

Kiosk rows belong to PR 6b; assign / backfill writes to 6b / 6c.
"""

import io

import pytest
from fastapi import status

import app.api.endpoints.work_orders as work_orders_endpoint
import app.services.pdf_text_reader as pdf_text_reader
from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.user import UserRole
from app.models.work_order import WorkOrder
from app.models.work_order_template import WorkOrderTemplate
from app.services.audit_service import AuditService, AuditWriteError
from app.services.laser_nest_parts_matcher import (
    FLAG_NOT_LASER_CUT,
    REASON_NO_UNIT,
    REASON_SPLICE,
    NestMatchInput,
    match_nests,
    quantity_warnings,
    unit_candidates_for_job,
)
from app.services.laser_nest_parts_table import parse_nest_report_text
from app.services.pdf_text_reader import PdfReadError
from tests.api.test_laser_nest_parts import upload_dir  # noqa: F401 - autouse fixture, re-exported so it runs here too
from tests.api.test_laser_nest_parts import (
    CNC,
    COMPANY_A,
    COMPANY_B,
    JOB,
    ROWS,
    Unit,
    _confirmed_import,
    _part,
    _zip,
    api_token_headers,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    nest_pdf,
    row,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

HEADER = "# Reference Sheet Total Missing Weight Dimensions"


def rows_of(*lines, job: str = JOB, total: int = 6):
    body = [f"Job {job}", "Ref R-1 Quantity 3", HEADER]
    body += [f"{index} {reference} 3 {total} 0 0.5 1.000 2.000x" for index, reference in enumerate(lines, start=1)]
    return parse_nest_report_text(["\n".join(body)]).rows


def matches_of(result, key="n"):
    return {match.row_index: match for match in result["nests"][key]["_matches"]}


def laser_child(db, parent: WorkOrder) -> WorkOrder:
    db.expire_all()
    return db.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()


# --------------------------------------------------------------------------- #
# Matcher
# --------------------------------------------------------------------------- #
class TestMatcherMatrix:
    def test_no_unit_prefix_leaves_every_row_unmatched_with_a_warning(self, db_session):
        Unit(db_session)
        rows = rows_of("TEST-A_ITEM 7_ZZ", job="QQ-999-OTHER-JOB000001")
        result = match_nests(
            db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", "QQ-999-OTHER-JOB000001", rows)]
        )
        nest = result["nests"]["n"]
        assert nest["unit"] is None and nest["unit_candidates"] == []
        assert matches_of(result)[1].status == "unmatched" and matches_of(result)[1].reason == REASON_NO_UNIT
        assert any("No unit's drawing number matches" in warning for warning in nest["warnings"])

    def test_a_job_that_names_no_drawing_followed_by_a_dash_is_no_unit(self, db_session):
        """``ZZ-100-TEST-AB-...`` starts with ``ZZ-100-TEST-A`` but not ``ZZ-100-TEST-A-``; only the
        decoy ``ZZ-100-`` prefix qualifies."""
        unit = Unit(db_session)
        candidates = unit_candidates_for_job(db_session, COMPANY_A, "ZZ-100-TEST-AB-JOB000001")
        assert [part.id for part in candidates] == [unit.decoy.id]

    def test_several_equally_long_prefixes_pick_none(self, db_session):
        unit = Unit(db_session)
        twin = _part(db_session, "ZZ-100-TEST-A-TWIN", drawing="ZZ-100-TEST-A", part_type="assembly")
        db_session.commit()
        rows = rows_of("TEST-A_ITEM 7_ZZ")
        result = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows)])
        nest = result["nests"]["n"]
        assert nest["unit"] is None
        assert sorted(c["part_id"] for c in nest["unit_candidates"]) == sorted([unit.part.id, twin.id])
        assert matches_of(result)[1].status == "unmatched"
        assert any("Several units match" in warning for warning in nest["warnings"])

    def test_the_planners_unit_pick_wins_over_the_prefix(self, db_session):
        unit = Unit(db_session)
        _part(db_session, "ZZ-100-TEST-A-TWIN", drawing="ZZ-100-TEST-A", part_type="assembly")
        db_session.commit()
        rows = rows_of("TEST-A_ITEM 7_ZZ")
        result = match_nests(
            db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows)], unit_part_id=unit.part.id
        )
        assert result["nests"]["n"]["unit"]["part_id"] == unit.part.id
        assert matches_of(result)[1].part_id == unit.part_for("7").id

    def test_a_deleted_unit_is_never_found(self, db_session):
        unit = Unit(db_session)
        unit.part.is_deleted = True
        db_session.commit()
        assert [part.id for part in unit_candidates_for_job(db_session, COMPANY_A, JOB)] == [unit.decoy.id]

    def test_splice_pieces_named_only_by_find_number_are_offered_not_picked(self, db_session):
        unit = Unit(db_session)
        # Two more pieces of a bare "50", with no splice_group set -- only their 50-n find numbers.
        from app.models.bom import BOMItem

        for n in (1, 2, 3):
            component = _part(db_session, f"TU-1000-50-{n}")
            db_session.add(
                BOMItem(
                    bom_id=unit.bom.id,
                    component_part_id=component.id,
                    item_number=900 + n,
                    quantity=1,
                    item_type="make",
                    line_type="component",
                    find_number=f"50-{n}",
                    company_id=COMPANY_A,
                )
            )
        db_session.commit()
        result = match_nests(
            db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows_of("TEST-A_ITEM 50_ZZ"))]
        )
        match = matches_of(result)[1]
        assert (match.status, match.reason, match.part_id) == ("unmatched", REASON_SPLICE, None)
        assert sorted(c["find_number"] for c in match.candidates) == ["50-1", "50-2", "50-3"]

    def test_a_splice_piece_named_exactly_is_proposed(self, db_session):
        unit = Unit(db_session)
        result = match_nests(
            db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows_of("TEST-A_ITEM 27-2_ZZ"))]
        )
        match = matches_of(result)[1]
        assert match.status == "proposed" and match.part_id == unit.part_for("27-2").id

    def test_a_customer_supplied_line_is_proposed_and_flagged(self, db_session):
        unit = Unit(db_session)
        unit.components["12"][0][1].sourcing = "customer_supplied"
        db_session.commit()
        result = match_nests(
            db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows_of("TEST-A_ITEM 12_ZZ"))]
        )
        match = matches_of(result)[1]
        assert match.status == "proposed" and FLAG_NOT_LASER_CUT in match.flags

    def test_a_deleted_component_is_never_proposed(self, db_session):
        unit = Unit(db_session)
        unit.part_for("7").is_deleted = True
        db_session.commit()
        result = match_nests(
            db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows_of("TEST-A_ITEM 7_ZZ"))]
        )
        match = matches_of(result)[1]
        assert match.status == "unmatched" and match.part_id is None

    def test_never_matched_by_part_number_or_description(self, db_session):
        unit = Unit(db_session)
        reference = f"{unit.part_for('7').part_number}_ZZ BRACKET"  # no ITEM token
        result = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows_of(reference))])
        assert matches_of(result)[1].status == "unmatched" and matches_of(result)[1].candidates == []

    def test_different_totals_on_two_nests_of_one_job_warn_once(self, db_session):
        Unit(db_session)
        first = rows_of("TEST-A_ITEM 12_ZZ PLATE", total=12)
        second = rows_of("TEST-A_ITEM 12_ZZ PLATE", total=16)
        result = match_nests(
            db_session,
            company_id=COMPANY_A,
            nests=[NestMatchInput("a", JOB, first), NestMatchInput("b", JOB, second)],
            units=3,
        )
        warnings = [w for w in result["quantity_warnings"] if "different job totals" in w]
        assert len(warnings) == 1 and "12, 16" in warnings[0]

    def test_the_same_total_on_two_nests_is_never_summed(self, db_session):
        Unit(db_session)  # BOM: 4 per unit for find 12
        first = rows_of("TEST-A_ITEM 12_ZZ PLATE", total=12)
        second = rows_of("TEST-A_ITEM 12_ZZ PLATE", total=12)
        result = match_nests(
            db_session,
            company_id=COMPANY_A,
            nests=[NestMatchInput("a", JOB, first), NestMatchInput("b", JOB, second)],
            units=3,
        )
        assert result["quantity_warnings"] == []  # 12 / 3 = 4 per unit, the BOM's figure

    def test_blank_units_skip_the_count_check_but_not_the_differing_totals_check(self, db_session):
        Unit(db_session)
        first = rows_of("TEST-A_ITEM 12_ZZ PLATE", total=7)
        alone = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("a", JOB, first)], units=None)
        assert alone["quantity_warnings"] == []
        uneven = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("a", JOB, first)], units=3)
        assert any("does not divide evenly over 3 units" in w for w in uneven["quantity_warnings"])
        second = rows_of("TEST-A_ITEM 12_ZZ PLATE", total=8)
        both = match_nests(
            db_session,
            company_id=COMPANY_A,
            nests=[NestMatchInput("a", JOB, first), NestMatchInput("b", JOB, second)],
            units=None,
        )
        assert any("different job totals" in w for w in both["quantity_warnings"])

    def test_a_stated_quantity_that_disagrees_with_the_bom_warns_without_units(self, db_session):
        Unit(db_session)  # find 120-1 is 4 per unit on the BOM
        rows = rows_of("ANGLE _ITEM 120-1_QTY 2 PER UN-TEST-A")
        result = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows)])
        group = [("n", rows, result["nests"]["n"]["_matches"])]
        assert any("the nest says 2 per unit" in w for w in quantity_warnings(group, None))


# --------------------------------------------------------------------------- #
# Writes: tenancy, RBAC, required audit, reader failures
# --------------------------------------------------------------------------- #
class TestWrites:
    def test_import_into_another_companys_work_order_is_404_and_writes_nothing(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        other_parent = make_parent(db_session, company_id=COMPANY_B)
        resp = import_package(
            client,
            headers_for(admin),
            other_parent.id,
            rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
        )
        assert resp.status_code == status.HTTP_404_NOT_FOUND, resp.text
        assert db_session.query(LaserNestPart).count() == 0
        assert db_session.query(LaserNestPartRecord).count() == 0

    def test_another_companys_unit_pick_is_404_and_writes_nothing(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        other = Unit(db_session, company_id=COMPANY_B)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[], unit_part_id=other.part.id)])
        assert resp.status_code == status.HTTP_404_NOT_FOUND, resp.text
        assert db_session.query(LaserNest).count() == 0

    def test_rows_never_resolve_to_another_companys_bom(self, client, db_session):
        """Company B has the same drawing; company A's import proposes nothing from B's BOM."""
        admin = make_user(db_session)
        Unit(db_session, company_id=COMPANY_B)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        links = db_session.query(LaserNestPart).all()
        assert len(links) == 3
        assert all(link.part_id is None and link.unit_part_id is None for link in links)
        assert all(link.company_id == COMPANY_A for link in links)

    def test_the_match_read_never_resolves_another_companys_unit_by_prefix(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session, company_id=COMPANY_B)
        resp = client.post(
            "/api/v1/laser-nests/parts/match",
            headers=headers_for(admin),
            json={
                "nests": [
                    {
                        "key": "a",
                        "job": JOB,
                        "rows": [{"row_index": 1, "reference_raw": "TEST-A_ITEM 7_ZZ", "sheet_qty": 3, "total_qty": 6}],
                    }
                ]
            },
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        nest = resp.json()["nests"][0]
        assert nest["unit"] is None and nest["rows"][0]["part_id"] is None

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER])
    def test_the_match_read_rejects_floor_and_viewer_roles(self, client, db_session, role):
        user = make_user(db_session, role=role)
        resp = client.post(
            "/api/v1/laser-nests/parts/match",
            headers=headers_for(user),
            json={"nests": [{"key": "a", "rows": []}]},
        )
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    def test_a_confirmation_writes_its_required_audit_row(self, client, db_session):
        admin, unit, _parent = _confirmed_import(client, db_session)
        nest = db_session.query(LaserNest).one()
        rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "laser_nest_parts", AuditLog.resource_id == nest.id)
            .all()
        )
        assert len(rows) == 1
        assert rows[0].user_id == admin.id and rows[0].company_id == COMPANY_A
        assert rows[0].extra_data["confirmed_count"] == 1 and rows[0].extra_data["row_count"] == 3

    def test_a_reader_failure_never_fails_the_import(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)

        def timeout(content, limits, *, layout=False):
            raise PdfReadError("simulated timeout", reason="timeout")

        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", timeout)
        resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert db_session.query(LaserNest).count() == 1
        assert db_session.query(LaserNestPart).count() == 0

    def test_a_reader_failure_never_fails_the_preview(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        parent = make_parent(db_session)

        def fake_extract(pdf_path, file_name, company_id=None, **kwargs):
            return {"cnc_number": CNC, "planned_runs": 3, "extraction_confidence": "high", "source": "ai"}

        def timeout(content, limits, *, layout=False):
            raise PdfReadError("simulated timeout", reason="timeout")

        monkeypatch.setattr(work_orders_endpoint, "extract_nest_fields_from_pdf", fake_extract)
        monkeypatch.setattr(work_orders_endpoint, "match_sheet_parts", lambda *a, **k: None)
        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", timeout)
        resp = client.post(
            f"/api/v1/work-orders/{parent.id}/laser-nest-packages/preview",
            headers=headers_for(admin),
            files={"file": ("nests.zip", io.BytesIO(_zip(**{"99001.pdf": nest_pdf()})), "application/zip")},
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        table = resp.json()["nests"][0]["parts_table"]
        assert table["rows"] == []
        assert any("simulated timeout" in warning for warning in table["warnings"])

    def test_an_api_token_may_import_proposals_without_confirming(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(client, api_token_headers(client, admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert {link.status for link in db_session.query(LaserNestPart).all()} == {"proposed"}
        assert db_session.query(LaserNestPartRecord).count() == 0

    def test_an_unchecked_decision_never_confirms(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(
            client,
            headers_for(admin),
            parent.id,
            rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": False}])],
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        link = db_session.query(LaserNestPart).filter_by(row_index=1).one()
        assert link.status != "confirmed" and link.confirmed_by is None
        assert db_session.query(LaserNestPartRecord).count() == 0


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #
class TestLedgerMatrix:
    def test_a_reimport_over_proposals_only_writes_no_ledger_row(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        assert import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])]).status_code == 200
        resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        assert db_session.query(LaserNestPartRecord).count() == 0
        assert db_session.query(LaserNestPart).count() == 3  # only the new nest's rows

    def test_an_api_token_may_reimport_when_no_link_is_confirmed(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        assert import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])]).status_code == 200
        resp = import_package(client, api_token_headers(client, admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text

    def test_the_document_delete_route_refuses_a_nest_pdf_the_ledger_names(self, client, db_session):
        admin, _unit, parent = _confirmed_import(client, db_session)
        old_document_id = db_session.query(LaserNest).one().document_id
        assert import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])]).status_code == 200
        db_session.expire_all()
        assert db_session.query(LaserNest).filter(LaserNest.document_id == old_document_id).count() == 0
        resp = client.delete(f"/api/v1/documents/{old_document_id}", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "append-only" in resp.json()["detail"]
        db_session.expire_all()
        document = db_session.query(Document).filter(Document.id == old_document_id).one()
        assert not getattr(document, "is_deleted", False)


# --------------------------------------------------------------------------- #
# Carry (owner decision Q3)
# --------------------------------------------------------------------------- #
class TestCarryMatrix:
    def test_a_deleted_part_is_skipped_and_reported(self, client, db_session):
        admin, unit, parent = _confirmed_import(client, db_session)
        laser = laser_child(db_session, parent)
        unit.part_for("7").is_deleted = True
        db_session.commit()
        resp = client.post(
            f"/api/v1/work-orders/{laser.id}/duplicate", json={"quantity_ordered": 3}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        changes = resp.json()["nest_part_changes"]
        assert [(c["row_index"], c["status"], c["reason"]) for c in changes] == [(1, "unmatched", "part_not_available")]
        new_nest = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first()
        carried = db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest.id, row_index=1).one()
        assert (carried.status, carried.part_id) == ("unmatched", None)

    def test_a_token_built_duplicate_lands_confirmations_as_proposals(self, client, db_session):
        admin, unit, parent = _confirmed_import(client, db_session)
        laser = laser_child(db_session, parent)
        before = db_session.query(LaserNestPartRecord).count()
        resp = client.post(
            f"/api/v1/work-orders/{laser.id}/duplicate",
            json={"quantity_ordered": 3},
            headers=api_token_headers(client, admin),
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        changes = resp.json()["nest_part_changes"]
        assert [(c["row_index"], c["status"], c["reason"]) for c in changes] == [(1, "proposed", "api_token")]
        new_nest = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first()
        carried = db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest.id, row_index=1).one()
        assert (carried.status, carried.part_id, carried.confirmed_by) == ("proposed", unit.part_for("7").id, None)
        assert db_session.query(LaserNestPartRecord).count() == before

    def test_a_lost_required_audit_on_a_carried_confirmation_rolls_back(self, client, db_session, monkeypatch):
        admin, _unit, parent = _confirmed_import(client, db_session)
        laser = laser_child(db_session, parent)
        work_orders_before = db_session.query(WorkOrder).count()
        records_before = db_session.query(LaserNestPartRecord).count()
        original = AuditService.log_required

        def failing(self, *args, **kwargs):
            if kwargs.get("resource_type") == "laser_nest_parts":
                raise AuditWriteError("simulated")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", failing)
        resp = client.post(
            f"/api/v1/work-orders/{laser.id}/duplicate", json={"quantity_ordered": 3}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, resp.text
        db_session.expire_all()
        assert db_session.query(WorkOrder).count() == work_orders_before
        assert db_session.query(LaserNestPartRecord).count() == records_before
        assert db_session.query(LaserNest).count() == 1

    def test_a_template_use_carries_an_unchanged_confirmation(self, client, db_session):
        admin, unit, parent = _confirmed_import(client, db_session)
        laser = laser_child(db_session, parent)
        saved = client.post(
            "/api/v1/work-order-templates/",
            json={"source_work_order_id": laser.id, "name": "ZZ nest template"},
            headers=headers_for(admin),
        )
        assert saved.status_code == status.HTTP_201_CREATED, saved.text
        resp = client.post(
            f"/api/v1/work-order-templates/{saved.json()['id']}/use", json={}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        assert resp.json()["nest_part_changes"] == []
        new_nest = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first()
        carried = db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest.id, row_index=1).one()
        assert (carried.status, carried.match_source, carried.part_id) == (
            "confirmed",
            "copied",
            unit.part_for("7").id,
        )
        assert carried.confirmed_by == admin.id
        record = db_session.query(LaserNestPartRecord).filter_by(laser_nest_id=new_nest.id).one()
        assert record.event == "confirmed"

    def test_a_template_nest_replace_clears_captured_confirmations(self, client, db_session):
        admin, _unit, parent = _confirmed_import(client, db_session)
        laser = laser_child(db_session, parent)
        headers = headers_for(admin)
        saved = client.post(
            "/api/v1/work-order-templates/",
            json={"source_work_order_id": laser.id, "name": "ZZ nest template"},
            headers=headers,
        )
        assert saved.status_code == status.HTTP_201_CREATED, saved.text
        template_id = saved.json()["id"]
        listing = client.get(f"/api/v1/work-order-templates/{template_id}/nests", headers=headers).json()
        [entry] = listing["nests"]
        captured = self._captured_parts(db_session, template_id)
        assert [p["status"] for p in captured] == ["confirmed", "proposed", "proposed"]

        resp = client.post(
            f"/api/v1/work-order-templates/{template_id}/nests/{entry['nest_key']}/replace",
            headers=headers,
            data={
                "reason_code": "program_optimized",
                "change_notes": "Tighter spacing.",
                "expected_plan_captured_at": listing["plan_captured_at"],
            },
            files={"file": ("99001-b.pdf", nest_pdf(ROWS[:2]), "application/pdf")},
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        new_document_id = resp.json()["nest"]["document_id"]
        captured = self._captured_parts(db_session, template_id)
        assert [(p["row_index"], p["status"]) for p in captured] == [(1, "proposed"), (2, "proposed")]
        assert {p["document_id"] for p in captured} == {new_document_id}

        # A use of the replaced template carries no confirmation it never had.
        used = client.post(f"/api/v1/work-order-templates/{template_id}/use", json={}, headers=headers)
        assert used.status_code == status.HTTP_201_CREATED, used.text
        new_nest = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first()
        statuses = {link.status for link in db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest.id)}
        assert statuses == {"proposed"}

    @staticmethod
    def _captured_parts(db_session, template_id):
        db_session.expire_all()
        template = db_session.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one()
        nests = template.plan_snapshot["laser_nests"]
        assert len(nests) == 1
        return sorted(nests[0].get("parts", []), key=lambda p: p["row_index"])
