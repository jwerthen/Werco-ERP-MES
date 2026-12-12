"""PR 7c brief, test matrix -- BOM revision compare (Tests row 8) and the exports by revision.

``tests/api/test_bom_compare_exports.py`` is the happy-path tour over one rich fixture. This file
is the matrix behind it, one property per test:

* **Compare keys.** A find # pairs trimmed, whitespace-collapsed and case-blind; a blank and a
  whitespace-only find # both fall back to the item number; a find # duplicated on one side only
  splits by component, and when the leftovers sit on BOTH sides they go to ``unmatched`` -- never
  paired silently. Every compared field is reported on its own; quantity has a tolerance and the
  vocabulary fields are case-blind. Swapping the two sides swaps added and removed.
* **Compare gates.** Any signed-in person may compare (it is a read, like ``GET /bom/{id}``); no
  credential is 401. Unknown / soft-deleted / other-company BOMs are one 404, and a mix of a BOM
  from each company is 404 too, without naming either. A read-only API token may compare; an
  AI-external one may not (the route is not on the AI-external allowlist).
* **BOM export.** Two BOMs whose labels differ only in case are a 409 (and no audit row); a part
  with no active BOM is 404; a soft-deleted BOM is 404 by id and by label; ``columns`` narrows
  the file; an oversized BOM is 400 and unaudited; the audit row names the revision. A read-only
  API token is refused (the "Data Export" tag is denied to it).
* **Change-log export by revision over HTTP** lays out the requested revision's lines, the label
  matched case- and whitespace-blind, and falls back to the active BOM when the labelled one is
  deleted.
* **MCP.** ``compare_bom_revisions`` and ``export_bom`` are in the catalog under those names, the
  read-only listing carries compare and not export, and the AI-external listing carries neither.

The revisions are built directly as rows (two BOMs per part are allowed since migration 144),
never through the PR 7b verbs. Fictitious data only: ZZ-100-TEST-A (rev 0 / rev 1),
ZZ-200-TEST-B, ZZ-201-TEST-C, ZZ-202-TEST-D.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.endpoints import exports as exports_endpoint
from app.core.config import settings
from app.main import app
from app.mcp.catalog import build_catalog
from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, CONVENIENCE_TOOLS, SHADOWED_OPERATIONS
from app.mcp.server import ai_external_view, read_only_view
from app.models.audit_log import AuditLog
from app.models.bom import BOM, UNIQUE_BOM_REVISION_NORMALIZED, BOMItem
from app.models.company import Company
from app.models.part import Part
from app.models.user import UserRole
from app.services import bom_export_service
from app.services.part_change_export_service import sheet_bom
from tests.api.export_audit_helpers import committed_export_rows
from tests.api.test_bom_per_revision_pin import _part
from tests.api.test_export_gate_and_audit import headers_for, make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
COMPARE = f"{API}/bom/compare"
BOM_EXPORT = f"{API}/exports/bom/export"

# (find_number, item_number, component, quantity, overrides for any other BOMItem column)
Line = Tuple[Optional[str], int, Part, float, Dict[str, Any]]


def _as_pre_147_database(db: Session) -> None:
    """Drop migration 147's normalized label index for this test only (``db_session`` rebuilds the
    schema per test). Since 147 two live BOMs of one part whose labels differ only in case or
    spaces cannot be stored; the exports' 409 stays as a defence for a database that predates it."""
    db.execute(text(f"DROP INDEX {UNIQUE_BOM_REVISION_NORMALIZED}"))


def _bom(db: Session, part: Part, revision: str, lines: Sequence[Line], *, is_active: bool) -> BOM:
    bom = BOM(part_id=part.id, revision=revision, status="released", is_active=is_active, company_id=part.company_id)
    db.add(bom)
    db.flush()
    for find, item_number, component, quantity, extra in lines:
        values: Dict[str, Any] = {
            "item_type": "buy",
            "line_type": "component",
            "sourcing": "in_house",
            "unit_of_measure": "each",
            "is_optional": False,
        }
        values.update(extra)
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=item_number,
                find_number=find,
                quantity=quantity,
                company_id=part.company_id,
                **values,
            )
        )
    db.flush()
    return bom


@pytest.fixture
def parts(db_session: Session) -> Dict[str, Part]:
    return {
        "a": _part(db_session, "ZZ-100-TEST-A", "assembly"),
        "b": _part(db_session, "ZZ-200-TEST-B", "purchased"),
        "c": _part(db_session, "ZZ-201-TEST-C", "purchased"),
        "d": _part(db_session, "ZZ-202-TEST-D", "purchased"),
    }


def _pair(db: Session, parts, rev0: Sequence[Line], rev1: Sequence[Line]) -> Tuple[BOM, BOM]:
    old = _bom(db, parts["a"], "0", rev0, is_active=False)
    new = _bom(db, parts["a"], "1", rev1, is_active=True)
    db.commit()
    return old, new


def _compare(client, headers, old: BOM, new: BOM):
    return client.get(COMPARE, headers=headers, params={"from_bom_id": old.id, "to_bom_id": new.id})


def _body(client, headers, old: BOM, new: BOM) -> Dict[str, Any]:
    response = _compare(client, headers, old, new)
    assert response.status_code == 200, response.text
    return response.json()


def _statuses(body: Dict[str, Any]) -> List[Tuple[str, str]]:
    return sorted((row["key"], row["status"]) for row in body["rows"])


# =========================================================================== compare: keys


class TestCompareKeys:
    def test_find_numbers_pair_trimmed_whitespace_collapsed_and_case_blind(
        self, client, auth_headers, db_session, parts
    ):
        b = parts["b"]
        old, new = _pair(
            db_session,
            parts,
            [("1a", 10, b, 1.0, {}), ("10  -1", 20, b, 1.0, {})],
            [(" 1A ", 10, b, 1.0, {}), ("10 -1", 20, b, 1.0, {})],
        )
        body = _body(client, auth_headers, old, new)
        assert _statuses(body) == [("Find # 10 -1", "unchanged"), ("Find # 1A", "unchanged")]
        assert {row["match_basis"] for row in body["rows"]} == {"find_number"}
        assert body["unmatched"] == []

    def test_blank_and_whitespace_find_numbers_key_on_the_item_number(self, client, auth_headers, db_session, parts):
        b, c = parts["b"], parts["c"]
        old, new = _pair(
            db_session,
            parts,
            [(None, 10, b, 1.0, {}), ("", 20, c, 1.0, {}), (None, 30, b, 1.0, {})],
            [("   ", 10, b, 1.0, {}), (None, 20, c, 3.0, {}), (None, 31, b, 1.0, {})],
        )
        body = _body(client, auth_headers, old, new)
        assert _statuses(body) == [
            ("Item 10", "unchanged"),
            ("Item 20", "changed"),
            ("Item 30", "removed"),
            ("Item 31", "added"),
        ]
        assert {row["match_basis"] for row in body["rows"]} == {"item_number"}

    def test_a_find_number_and_an_item_number_never_pair(self, client, auth_headers, db_session, parts):
        b = parts["b"]
        old, new = _pair(db_session, parts, [("10", 99, b, 1.0, {})], [(None, 10, b, 1.0, {})])
        body = _body(client, auth_headers, old, new)
        assert _statuses(body) == [("Find # 10", "removed"), ("Item 10", "added")]

    def test_duplicate_find_number_on_one_side_splits_by_component(self, client, auth_headers, db_session, parts):
        b, c = parts["b"], parts["c"]
        old, new = _pair(db_session, parts, [("5", 10, b, 1.0, {})], [("5", 10, b, 1.0, {}), ("5", 11, c, 2.0, {})])
        body = _body(client, auth_headers, old, new)
        assert sorted((row["status"], row["match_basis"]) for row in body["rows"]) == [
            ("added", "find_number+component"),
            ("unchanged", "find_number+component"),
        ]
        added = next(row for row in body["rows"] if row["status"] == "added")
        assert added["to_line"]["component_part_number"] == "ZZ-201-TEST-C" and added["from_line"] is None
        assert body["unmatched"] == []

    def test_duplicate_leftovers_on_both_sides_are_unmatched_never_paired(
        self, client, auth_headers, db_session, parts
    ):
        # Two lines at find # 5 become one line of a third component: which one "became" it is
        # unknowable, so nothing is called added, removed or changed.
        b, c, d = parts["b"], parts["c"], parts["d"]
        old, new = _pair(db_session, parts, [("5", 10, b, 1.0, {}), ("5", 11, c, 1.0, {})], [("5", 10, d, 1.0, {})])
        body = _body(client, auth_headers, old, new)
        assert body["rows"] == []
        (group,) = body["unmatched"]
        assert group["key"] == "Find # 5" and group["reason"]
        assert sorted(line["component_part_number"] for line in group["from_lines"]) == [
            "ZZ-200-TEST-B",
            "ZZ-201-TEST-C",
        ]
        assert [line["component_part_number"] for line in group["to_lines"]] == ["ZZ-202-TEST-D"]
        assert (body["summary"]["unmatched_from"], body["summary"]["unmatched_to"]) == (2, 1)
        assert body["summary"]["added"] == body["summary"]["removed"] == body["summary"]["changed"] == 0

    def test_the_same_component_twice_under_one_find_number_is_unmatched(self, client, auth_headers, db_session, parts):
        b = parts["b"]
        old, new = _pair(
            db_session,
            parts,
            [("8", 10, b, 1.0, {}), ("8", 11, b, 1.0, {})],
            [("8", 10, b, 1.0, {}), ("8", 11, b, 2.0, {})],
        )
        body = _body(client, auth_headers, old, new)
        assert body["rows"] == []
        (group,) = body["unmatched"]
        assert (len(group["from_lines"]), len(group["to_lines"])) == (2, 2)

    def test_swapping_the_sides_swaps_added_and_removed(self, client, auth_headers, db_session, parts):
        b, c = parts["b"], parts["c"]
        old, new = _pair(db_session, parts, [("1", 10, b, 1.0, {})], [("2", 20, c, 1.0, {})])
        forward = _body(client, auth_headers, old, new)
        backward = _body(client, auth_headers, new, old)
        assert _statuses(forward) == [("Find # 1", "removed"), ("Find # 2", "added")]
        assert _statuses(backward) == [("Find # 1", "added"), ("Find # 2", "removed")]
        assert (backward["from_bom"]["revision"], backward["to_bom"]["revision"]) == ("1", "0")

    def test_an_empty_revision_reports_every_line_added(self, client, auth_headers, db_session, parts):
        b, c = parts["b"], parts["c"]
        old, new = _pair(db_session, parts, [], [("1", 10, b, 1.0, {}), ("2", 20, c, 1.0, {})])
        body = _body(client, auth_headers, old, new)
        assert body["from_bom"]["line_count"] == 0 and body["to_bom"]["line_count"] == 2
        assert body["summary"] == {
            "added": 2,
            "removed": 0,
            "changed": 0,
            "unchanged": 0,
            "unmatched_from": 0,
            "unmatched_to": 0,
        }

    def test_rows_come_back_in_item_order(self, client, auth_headers, db_session, parts):
        b = parts["b"]
        lines: List[Line] = [(str(n), n * 10, b, 1.0, {}) for n in (3, 1, 2)]
        old, new = _pair(db_session, parts, lines, lines)
        body = _body(client, auth_headers, old, new)
        assert [row["key"] for row in body["rows"]] == ["Find # 1", "Find # 2", "Find # 3"]


# =========================================================================== compare: fields


@pytest.mark.parametrize(
    "field, before, after",
    [
        ("unit_of_measure", {"unit_of_measure": "each"}, {"unit_of_measure": "feet"}),
        ("sourcing", {"sourcing": "in_house"}, {"sourcing": "customer_supplied"}),
        ("splice_group", {}, {"splice_group": "A"}),
        ("item_type", {"item_type": "buy"}, {"item_type": "make"}),
        ("line_type", {"line_type": "component"}, {"line_type": "reference"}),
        ("reference_designator", {}, {"reference_designator": "R1"}),
        ("is_optional", {"is_optional": False}, {"is_optional": True}),
    ],
)
def test_each_compared_field_is_reported_on_its_own(client, auth_headers, db_session, parts, field, before, after):
    b = parts["b"]
    old, new = _pair(db_session, parts, [("1", 10, b, 1.0, before)], [("1", 10, b, 1.0, after)])
    (row,) = _body(client, auth_headers, old, new)["rows"]
    assert row["status"] == "changed" and row["changed_fields"] == [field]


def test_quantity_within_tolerance_and_case_only_vocabulary_differences_are_unchanged(
    client, auth_headers, db_session, parts
):
    b = parts["b"]
    old, new = _pair(
        db_session,
        parts,
        [("1", 10, b, 1.0, {"unit_of_measure": "each", "item_type": "buy"})],
        [("1", 10, b, 1.0 + 1e-12, {"unit_of_measure": "EACH", "item_type": "BUY"})],
    )
    (row,) = _body(client, auth_headers, old, new)["rows"]
    assert row["status"] == "unchanged" and row["changed_fields"] == []


def test_several_differences_on_one_line_are_all_listed_in_display_order(client, auth_headers, db_session, parts):
    b, c = parts["b"], parts["c"]
    old, new = _pair(
        db_session,
        parts,
        [("1", 10, b, 1.0, {})],
        [("1", 10, c, 4.0, {"splice_group": "S", "sourcing": "customer_supplied"})],
    )
    (row,) = _body(client, auth_headers, old, new)["rows"]
    assert row["changed_fields"] == ["component", "quantity", "sourcing", "splice_group"]
    assert (row["from_line"]["component_part_number"], row["to_line"]["component_part_number"]) == (
        "ZZ-200-TEST-B",
        "ZZ-201-TEST-C",
    )


# =========================================================================== compare: gates


class TestCompareGates:
    @pytest.mark.parametrize("role", [UserRole.VIEWER, UserRole.OPERATOR, UserRole.SHIPPING, UserRole.QUALITY])
    def test_any_signed_in_person_may_compare(self, client, db_session, parts, role):
        b = parts["b"]
        old, new = _pair(db_session, parts, [("1", 10, b, 1.0, {})], [("1", 10, b, 2.0, {})])
        assert _compare(client, headers_for(make_user(db_session, role=role)), old, new).status_code == 200

    def test_no_credential_is_401(self, client, db_session, parts):
        old, new = _pair(db_session, parts, [], [])
        response = client.get(COMPARE, params={"from_bom_id": old.id, "to_bom_id": new.id})
        assert response.status_code == 401

    def test_unknown_and_soft_deleted_boms_are_404(self, client, auth_headers, db_session, parts):
        b = parts["b"]
        old, new = _pair(db_session, parts, [("1", 10, b, 1.0, {})], [("1", 10, b, 1.0, {})])
        params = {"from_bom_id": old.id, "to_bom_id": 999_999}
        assert client.get(COMPARE, headers=auth_headers, params=params).status_code == 404
        old.soft_delete(1)
        db_session.commit()
        assert _compare(client, auth_headers, old, new).status_code == 404

    @pytest.mark.parametrize("params", [{"from_bom_id": 0, "to_bom_id": 1}, {"from_bom_id": "x", "to_bom_id": 1}])
    def test_malformed_ids_are_422(self, client, auth_headers, params):
        assert client.get(COMPARE, headers=auth_headers, params=params).status_code == 422

    def test_mixing_a_bom_from_each_company_is_404_and_names_neither(self, client, auth_headers, db_session, parts):
        # Both companies hold ZZ-100-TEST-A rev 0; neither caller can reach across.
        b = parts["b"]
        ours = _bom(db_session, parts["a"], "0", [("1", 10, b, 1.0, {})], is_active=True)
        foreign_a = _part(db_session, "ZZ-100-TEST-A", "assembly", company_id=2)
        foreign_b = _part(db_session, "ZZ-200-TEST-B", "purchased", company_id=2)
        theirs = _bom(db_session, foreign_a, "0", [("1", 10, foreign_b, 9.0, {})], is_active=True)
        db_session.commit()

        for headers in (auth_headers, headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=2))):
            response = _compare(client, headers, ours, theirs)
            assert response.status_code == 404, response.text
            assert "ZZ-" not in response.text

    def test_compare_writes_nothing(self, client, auth_headers, db_session, parts):
        b = parts["b"]
        old, new = _pair(db_session, parts, [("1", 10, b, 1.0, {})], [("2", 10, b, 1.0, {})])
        stamps = [(bom.id, bom.updated_at, bom.is_active, bom.status) for bom in (old, new)]
        audit_before = db_session.query(AuditLog).count()
        assert _compare(client, auth_headers, old, new).status_code == 200
        db_session.expire_all()
        assert db_session.query(AuditLog).count() == audit_before
        assert [(bom.id, bom.updated_at, bom.is_active, bom.status) for bom in (old, new)] == stamps


# =========================================================================== API tokens


def _mint(client, db_session: Session, **extra) -> dict:
    admin = make_user(db_session, role=UserRole.ADMIN)
    holder = make_user(db_session, role=UserRole.MANAGER)
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "7c bot", **extra}, headers=headers_for(admin)
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


class TestApiTokens:
    def test_a_read_only_token_may_compare_but_not_export(self, client, db_session, parts):
        b = parts["b"]
        old, new = _pair(db_session, parts, [("1", 10, b, 1.0, {})], [("1", 10, b, 2.0, {})])
        headers = _mint(client, db_session, scope="read_only", ai_external=False)
        assert _compare(client, headers, old, new).status_code == 200
        assert client.get(BOM_EXPORT, headers=headers, params={"bom_id": old.id}).status_code == 403
        assert committed_export_rows("bom") == []

    def test_an_ai_external_token_may_not_compare(self, client, db_session, parts):
        company = db_session.query(Company).filter(Company.id == 1).one()
        company.allow_ai_egress = True  # past gate 1, so the refusal is the allowlist's
        b = parts["b"]
        old, new = _pair(db_session, parts, [("1", 10, b, 1.0, {})], [("1", 10, b, 2.0, {})])
        headers = _mint(client, db_session, scope="read_only", ai_external=True)
        response = _compare(client, headers, old, new)
        assert response.status_code == 403
        assert "ZZ-" not in response.text


# =========================================================================== BOM export


def _csv(response) -> List[Dict[str, str]]:
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text)))


@pytest.fixture
def exporter_headers(db_session: Session) -> dict:
    return headers_for(make_user(db_session, role=UserRole.ADMIN))


class TestBomExport:
    def test_two_labels_differing_only_in_case_are_409_and_unaudited(self, client, db_session, parts, exporter_headers):
        b = parts["b"]
        _as_pre_147_database(db_session)
        _bom(db_session, parts["a"], "a", [("1", 10, b, 1.0, {})], is_active=False)
        _bom(db_session, parts["a"], "A", [("1", 10, b, 2.0, {})], is_active=True)
        db_session.commit()
        response = client.get(BOM_EXPORT, headers=exporter_headers, params={"part_id": parts["a"].id, "revision": "a"})
        assert response.status_code == 409
        assert "bom_id" in response.json()["detail"]
        assert committed_export_rows("bom") == []

    def test_a_part_with_no_active_bom_is_404(self, client, db_session, parts, exporter_headers):
        _bom(db_session, parts["a"], "0", [("1", 10, parts["b"], 1.0, {})], is_active=False)
        db_session.commit()
        response = client.get(BOM_EXPORT, headers=exporter_headers, params={"part_id": parts["a"].id})
        assert response.status_code == 404
        assert committed_export_rows("bom") == []

    def test_a_soft_deleted_bom_is_404_by_id_and_by_label(self, client, db_session, parts, exporter_headers):
        old, _new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [("1", 10, parts["b"], 2.0, {})])
        old.soft_delete(1)
        db_session.commit()
        assert client.get(BOM_EXPORT, headers=exporter_headers, params={"bom_id": old.id}).status_code == 404
        by_label = {"part_id": parts["a"].id, "revision": "0"}
        assert client.get(BOM_EXPORT, headers=exporter_headers, params=by_label).status_code == 404
        assert committed_export_rows("bom") == []

    def test_an_inactive_revision_exports_its_own_lines_and_says_so(self, client, db_session, parts, exporter_headers):
        old, _new = _pair(
            db_session,
            parts,
            [("1", 10, parts["b"], 1.0, {}), ("2", 20, parts["c"], 3.0, {"splice_group": "S1"})],
            [("1", 10, parts["b"], 7.0, {})],
        )
        rows = _csv(
            client.get(BOM_EXPORT, headers=exporter_headers, params={"part_id": parts["a"].id, "revision": "0"})
        )
        assert [(row["find_number"], row["quantity"], row["splice_group"]) for row in rows] == [
            ("1", "1.0", ""),
            ("2", "3.0", "S1"),
        ]
        assert {(row["bom_revision"], row["bom_is_active"], row["bom_status"]) for row in rows} == {
            ("0", "False", "released")
        }
        assert {row["part_number"] for row in rows} == {"ZZ-100-TEST-A"}

    def test_columns_narrow_the_file(self, client, db_session, parts, exporter_headers):
        old, _new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [])
        params = {"bom_id": old.id, "columns": ["find_number", "component_part_number"]}
        response = client.get(BOM_EXPORT, headers=exporter_headers, params=params)
        assert response.status_code == 200, response.text
        header = next(csv.reader(io.StringIO(response.text)))
        assert header == ["find_number", "component_part_number"]

    def test_the_xlsx_header_is_the_full_column_list(self, client, db_session, parts, exporter_headers):
        old, _new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [])
        response = client.get(BOM_EXPORT, headers=exporter_headers, params={"bom_id": old.id, "format": "xlsx"})
        assert response.status_code == 200, response.text
        sheet = load_workbook(io.BytesIO(response.content)).active
        header = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
        assert len(header) == len(bom_export_service.BOM_EXPORT_COLUMNS)
        assert sheet.max_row == 2

    def test_an_oversized_bom_is_400_and_unaudited(self, client, db_session, parts, exporter_headers, monkeypatch):
        old, _new = _pair(db_session, parts, [(str(n), n, parts["b"], 1.0, {}) for n in range(1, 4)], [])
        monkeypatch.setattr(exports_endpoint, "MAX_EXPORT_ROWS", 2)
        assert client.get(BOM_EXPORT, headers=exporter_headers, params={"bom_id": old.id}).status_code == 400
        assert committed_export_rows("bom") == []

    def test_the_audit_row_names_the_part_and_revision(self, client, db_session, parts, exporter_headers):
        old, _new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [])
        params = {"part_id": parts["a"].id, "revision": "0"}
        assert client.get(BOM_EXPORT, headers=exporter_headers, params=params).status_code == 200
        (audit,) = committed_export_rows("bom")
        assert audit.resource_id == old.id
        assert audit.resource_identifier == "ZZ-100-TEST-A rev 0"


# =========================================================================== change-log export by revision


def _change_log_items(response) -> List[Any]:
    assert response.status_code == 200, response.text
    sheet = load_workbook(io.BytesIO(response.content)).active
    return [row[0] for row in sheet.iter_rows(min_row=6, max_col=1, values_only=True) if row[0] is not None]


class TestChangeLogByRevision:
    def test_the_sheet_lays_out_the_requested_revisions_lines(self, client, auth_headers, db_session, parts):
        _pair(
            db_session,
            parts,
            [("1", 10, parts["b"], 1.0, {}), ("2", 20, parts["c"], 1.0, {})],
            [("1", 10, parts["b"], 1.0, {}), ("3", 30, parts["d"], 1.0, {})],
        )
        url = f"{API}/parts/{parts['a'].id}/change-log/export"
        rev0 = _change_log_items(client.get(url, headers=auth_headers, params={"revision": " 0 "}))
        rev1 = _change_log_items(client.get(url, headers=auth_headers, params={"revision": "1"}))
        active = _change_log_items(client.get(url, headers=auth_headers))
        assert 2 in rev0 and 3 not in rev0
        assert 3 in rev1 and 2 not in rev1
        assert active == rev1

    def test_the_label_matches_case_blind(self, db_session, parts):
        lower = _bom(db_session, parts["a"], "b", [], is_active=False)
        _bom(db_session, parts["a"], "C", [], is_active=True)
        db_session.commit()
        assert sheet_bom(db_session, 1, parts["a"], revision=" B ").id == lower.id

    def test_a_deleted_labelled_bom_falls_back_to_the_active_one(self, db_session, parts):
        old, new = _pair(db_session, parts, [], [])
        old.soft_delete(1)
        db_session.commit()
        assert sheet_bom(db_session, 1, parts["a"], revision="0").id == new.id

    def test_another_companys_bom_at_the_label_is_never_used(self, db_session, parts):
        mine = _bom(db_session, parts["a"], "1", [], is_active=True)
        foreign = _part(db_session, "ZZ-100-TEST-A", "assembly", company_id=2)
        _bom(db_session, foreign, "0", [], is_active=True)
        db_session.commit()
        assert sheet_bom(db_session, 1, parts["a"], revision="0").id == mine.id

    def test_two_live_boms_sharing_the_label_are_409_as_the_bom_export_refuses(
        self, client, auth_headers, db_session, parts
    ):
        _as_pre_147_database(db_session)
        _bom(db_session, parts["a"], "0", [("1", 10, parts["b"], 1.0, {})], is_active=False)
        _bom(db_session, parts["a"], " 0 ", [("2", 20, parts["c"], 1.0, {})], is_active=True)
        db_session.commit()
        url = f"{API}/parts/{parts['a'].id}/change-log/export"
        response = client.get(url, headers=auth_headers, params={"revision": "0"})
        assert response.status_code == 409
        assert "more than one live bom" in response.json()["detail"].lower()
        assert committed_export_rows("part_change_log") == []
        # Both exports agree: the BOM export refuses the same label.
        export = client.get(BOM_EXPORT, headers=auth_headers, params={"part_id": parts["a"].id, "revision": "0"})
        assert export.status_code == 409

    def test_a_fallback_is_printed_on_the_sheet_and_recorded_in_the_audit_row(
        self, client, auth_headers, db_session, parts
    ):
        _old, new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [("3", 30, parts["d"], 1.0, {})])
        url = f"{API}/parts/{parts['a'].id}/change-log/export"
        response = client.get(url, headers=auth_headers, params={"revision": "Z"})
        assert _change_log_items(response) == [3]  # the active (rev 1) BOM's lines...
        sheet = load_workbook(io.BytesIO(response.content)).active
        assert sheet["C3"].value == "Rev. Z"
        assert sheet["D3"].value == "BOM lines: Rev. 1"  # ...never presented as rev Z's
        (audit,) = committed_export_rows("part_change_log")
        filters = audit.new_values["filters"]
        assert filters["revision"] == "Z"
        assert filters["bom_id"] == new.id and filters["bom_revision"] == "1"

    def test_a_matching_label_prints_no_disclosure(self, client, auth_headers, db_session, parts):
        old, _new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [])
        url = f"{API}/parts/{parts['a'].id}/change-log/export"
        response = client.get(url, headers=auth_headers, params={"revision": "0"})
        assert _change_log_items(response) == [1]
        assert load_workbook(io.BytesIO(response.content)).active["D3"].value is None
        (audit,) = committed_export_rows("part_change_log")
        assert audit.new_values["filters"]["bom_id"] == old.id


class TestListBomsByPart:
    def test_part_id_returns_only_that_parts_boms_every_revision(self, client, auth_headers, db_session, parts):
        old, new = _pair(db_session, parts, [("1", 10, parts["b"], 1.0, {})], [])
        other = _bom(db_session, parts["c"], "A", [], is_active=True)
        db_session.commit()
        response = client.get(
            f"{API}/bom/", headers=auth_headers, params={"part_id": parts["a"].id, "active_only": "false"}
        )
        assert response.status_code == 200, response.text
        ids = {row["id"] for row in response.json()}
        assert ids == {old.id, new.id} and other.id not in ids
        everything = client.get(f"{API}/bom/", headers=auth_headers, params={"active_only": "false"}).json()
        assert other.id in {row["id"] for row in everything}

    def test_another_companys_part_id_returns_nothing(self, client, auth_headers, db_session, parts):
        foreign = _part(db_session, "ZZ-100-TEST-A", "assembly", company_id=2)
        _bom(db_session, foreign, "0", [], is_active=True)
        db_session.commit()
        response = client.get(
            f"{API}/bom/", headers=auth_headers, params={"part_id": foreign.id, "active_only": "false"}
        )
        assert response.status_code == 200 and response.json() == []


# =========================================================================== MCP


@pytest.fixture(scope="module")
def catalog():
    return build_catalog(app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES)


class TestMcp:
    def test_both_routes_are_tools_under_their_names(self, catalog):
        by_name = {tool.name: tool for tool in catalog}
        compare = by_name["compare_bom_revisions"]
        assert (compare.method, compare.path) == ("GET", COMPARE)
        assert set(compare.input_schema["required"]) == {"from_bom_id", "to_bom_id"}
        assert compare.input_schema["additionalProperties"] is False
        export = by_name["export_bom"]
        assert (export.method, export.path) == ("GET", BOM_EXPORT)
        assert {"bom_id", "part_id", "revision", "format", "columns"} <= set(export.input_schema["properties"])

    def test_read_only_listing_has_compare_not_export(self, catalog):
        generated, _ = read_only_view(catalog, CONVENIENCE_TOOLS, deny_tags=settings.read_only_deny_tags)
        names = {tool.name for tool in generated}
        assert "compare_bom_revisions" in names
        assert "export_bom" not in names

    def test_ai_external_listing_has_neither(self, catalog):
        generated, _ = ai_external_view(catalog, CONVENIENCE_TOOLS, deny_tags=settings.read_only_deny_tags)
        names = {tool.name for tool in generated}
        assert not {"compare_bom_revisions", "export_bom"} & names
