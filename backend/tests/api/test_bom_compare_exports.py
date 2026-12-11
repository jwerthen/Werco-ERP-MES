"""PR 7c (D18): compare two BOM revisions, and export a BOM / change log BY REVISION.

* ``GET /bom/compare`` -- a pure read. Lines pair on the normalized find #, then item number, then
  find # + component; lines it cannot tell apart go to ``unmatched``, never paired silently.
* ``GET /exports/bom/export`` -- one revision's lines through ``export_safety``, audited.
* ``GET /parts/{id}/change-log/export?revision=`` -- lays out THAT revision's BOM lines.

The two revisions are built directly as rows (allowed since migration 144), never through the
PR 7b verbs. Fictitious data only: ZZ-100-TEST-A (rev 0 / rev 1), ZZ-200-TEST-B, ZZ-201-TEST-C.
"""

import csv
import io

import pytest
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.user import UserRole
from app.schemas.bom import BOMCompareLine
from app.services.bom_compare_service import diff_lines, line_key, normalize_find_number
from app.services.part_change_export_service import load_change_log_sheet
from tests.api.export_audit_helpers import committed_export_rows
from tests.api.test_bom_per_revision_pin import _part
from tests.api.test_export_gate_and_audit import headers_for, make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPARE = "/api/v1/bom/compare"
BOM_EXPORT = "/api/v1/exports/bom/export"


def _rev(db: Session, part, revision: str, lines, *, is_active: bool) -> BOM:
    """``lines``: (find_number, item_number, component, quantity, extra-kwargs)."""
    bom = BOM(part_id=part.id, revision=revision, status="released", is_active=is_active, company_id=part.company_id)
    db.add(bom)
    db.flush()
    for find, item_number, component, quantity, extra in lines:
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=item_number,
                find_number=find,
                quantity=quantity,
                item_type=extra.get("item_type", "buy"),
                line_type="component",
                sourcing=extra.get("sourcing", "in_house"),
                splice_group=extra.get("splice_group"),
                unit_of_measure="each",
                company_id=part.company_id,
            )
        )
    db.flush()
    return bom


@pytest.fixture
def world(db_session: Session):
    db = db_session
    a = _part(db, "ZZ-100-TEST-A", "assembly")
    b = _part(db, "ZZ-200-TEST-B", "purchased")
    c = _part(db, "ZZ-201-TEST-C", "purchased")
    d = _part(db, "ZZ-202-TEST-D", "purchased")
    e = _part(db, "ZZ-203-TEST-E", "purchased")
    rev0 = _rev(
        db,
        a,
        "0",
        [
            ("1", 10, b, 2.0, {}),  # qty changes
            ("2", 20, c, 1.0, {}),  # removed
            (None, 30, d, 1.0, {}),  # blank find #: keyed on item 30, unchanged
            ("5", 40, b, 1.0, {}),  # repeated find #: told apart by component
            ("5", 41, c, 1.0, {}),
            ("6", 50, b, 1.0, {}),  # component changes on the same find #
            ("7", 60, c, 1.0, {}),  # sourcing + splice change
            ("8", 70, b, 1.0, {}),  # ambiguous: same find #, same component, twice
            ("8", 71, b, 1.0, {}),
        ],
        is_active=False,
    )
    rev1 = _rev(
        db,
        a,
        "1",
        [
            (" 1 ", 10, b, 5.0, {}),
            ("3", 25, c, 4.0, {}),  # added
            ("", 30, d, 1.0, {}),
            ("5", 40, b, 1.0, {}),
            ("5", 41, c, 1.0, {}),
            ("5", 42, e, 1.0, {}),  # left over on the TO side only: added
            ("6", 50, c, 1.0, {}),
            ("7", 60, c, 1.0, {"sourcing": "customer_supplied", "splice_group": "7"}),
            ("8", 70, b, 2.0, {}),
        ],
        is_active=True,
    )
    db.commit()
    return {"a": a, "b": b, "c": c, "d": d, "e": e, "rev0": rev0, "rev1": rev1}


def _compare(client, headers, world, **params):
    query = {"from_bom_id": world["rev0"].id, "to_bom_id": world["rev1"].id, **params}
    return client.get(COMPARE, headers=headers, params=query)


def _row(body, key, status=None):
    matches = [row for row in body["rows"] if row["key"] == key and (status is None or row["status"] == status)]
    assert len(matches) == 1, (key, status, body["rows"])
    return matches[0]


# --------------------------------------------------------------------------- compare


def test_compare_pairs_lines_and_reports_each_difference(client, auth_headers, world):
    response = _compare(client, auth_headers, world)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["part_number"] == "ZZ-100-TEST-A"
    assert (body["from_bom"]["revision"], body["to_bom"]["revision"]) == ("0", "1")
    assert body["to_bom"]["is_active"] is True and body["from_bom"]["line_count"] == 9

    qty = _row(body, "Find # 1")
    assert qty["status"] == "changed" and qty["changed_fields"] == ["quantity"]
    assert (qty["from_line"]["quantity"], qty["to_line"]["quantity"]) == (2.0, 5.0)

    assert _row(body, "Find # 2")["status"] == "removed"
    added = _row(body, "Find # 3")
    assert added["status"] == "added" and added["from_line"] is None
    assert added["to_line"]["component_part_number"] == "ZZ-201-TEST-C"

    blank = _row(body, "Item 30")
    assert blank["status"] == "unchanged" and blank["match_basis"] == "item_number"

    repeated = [row for row in body["rows"] if row["key"] == "Find # 5"]
    assert sorted((row["status"], row["match_basis"]) for row in repeated) == [
        ("added", "find_number+component"),
        ("unchanged", "find_number+component"),
        ("unchanged", "find_number+component"),
    ]

    component = _row(body, "Find # 6")
    assert component["status"] == "changed" and component["changed_fields"] == ["component"]
    sourcing = _row(body, "Find # 7")
    assert sourcing["changed_fields"] == ["sourcing", "splice_group"]

    assert body["summary"] == {
        "added": 2,
        "removed": 1,
        "changed": 3,
        "unchanged": 3,
        "unmatched_from": 2,
        "unmatched_to": 1,
    }


def test_ambiguous_lines_go_to_unmatched_never_paired(client, auth_headers, world):
    body = _compare(client, auth_headers, world).json()
    assert not [row for row in body["rows"] if row["key"] == "Find # 8"]
    (group,) = body["unmatched"]
    assert group["key"] == "Find # 8"
    assert [line["item_number"] for line in group["from_lines"]] == [70, 71]
    assert [line["quantity"] for line in group["to_lines"]] == [2.0]


def test_compare_is_a_pure_read(client, auth_headers, db_session, world):
    before = db_session.query(AuditLog).count()
    assert _compare(client, auth_headers, world).status_code == 200
    assert db_session.query(AuditLog).count() == before
    db_session.refresh(world["rev0"])
    assert world["rev0"].is_active is False


def test_compare_refusals(client, auth_headers, db_session, world):
    assert _compare(client, auth_headers, world, to_bom_id=world["rev0"].id).status_code == 422

    other_part = _part(db_session, "ZZ-300-TEST-F", "assembly")
    other = _rev(db_session, other_part, "0", [("1", 10, world["b"], 1.0, {})], is_active=True)
    db_session.commit()
    assert _compare(client, auth_headers, world, to_bom_id=other.id).status_code == 422

    world["rev1"].soft_delete(1)
    db_session.commit()
    assert _compare(client, auth_headers, world).status_code == 404
    assert client.get(COMPARE, headers=auth_headers, params={"from_bom_id": world["rev0"].id}).status_code == 422


def test_another_companys_bom_is_404(client, db_session, world):
    foreign_user = make_user(db_session, role=UserRole.ADMIN, company_id=2)
    response = _compare(client, headers_for(foreign_user), world)
    assert response.status_code == 404
    assert "ZZ-" not in response.text


def test_find_number_and_item_number_keys_never_meet():
    assert normalize_find_number("  27 -1 ") == "27 -1"
    assert normalize_find_number("   ") is None
    by_find = BOMItem(id=1, find_number="10", item_number=99)
    by_item = BOMItem(id=2, find_number=None, item_number=10)
    assert line_key(by_find) != line_key(by_item)

    def line(item_id, item_number, component):
        return BOMCompareLine(bom_item_id=item_id, item_number=item_number, component_part_id=component, quantity=1)

    rows, unmatched = diff_lines([line(1, 99, 5)], [line(2, 10, 5)], {1: line_key(by_find), 2: line_key(by_item)})
    assert sorted(row.status for row in rows) == ["added", "removed"] and unmatched == []


# --------------------------------------------------------------------------- BOM export


def _csv(response):
    return list(csv.DictReader(io.StringIO(response.text)))


def test_bom_export_by_id_is_that_revision_only_and_audited(client, db_session, world):
    headers = headers_for(make_user(db_session, role=UserRole.MANAGER))
    response = client.get(BOM_EXPORT, headers=headers, params={"bom_id": world["rev0"].id})
    assert response.status_code == 200, response.text
    assert "attachment" in response.headers["content-disposition"]
    rows = _csv(response)
    assert {row["bom_revision"] for row in rows} == {"0"} and len(rows) == 9
    assert {row["component_part_number"] for row in rows} == {"ZZ-200-TEST-B", "ZZ-201-TEST-C", "ZZ-202-TEST-D"}
    (audit,) = committed_export_rows("bom")
    assert audit.resource_id == world["rev0"].id


def test_bom_export_by_part_and_revision_or_active(client, db_session, world):
    headers = headers_for(make_user(db_session, role=UserRole.ADMIN))
    part_id = world["a"].id
    by_label = _csv(client.get(BOM_EXPORT, headers=headers, params={"part_id": part_id, "revision": " 0 "}))
    assert {row["bom_revision"] for row in by_label} == {"0"}
    active = _csv(client.get(BOM_EXPORT, headers=headers, params={"part_id": part_id}))
    assert {row["bom_revision"] for row in active} == {"1"}
    assert client.get(BOM_EXPORT, headers=headers, params={"part_id": part_id, "revision": "9"}).status_code == 404


@pytest.mark.parametrize(
    "params", [{}, {"bom_id": 1, "part_id": 1}, {"bom_id": 1, "revision": "0"}], ids=["neither", "both", "id+rev"]
)
def test_bom_export_needs_exactly_one_selector(client, db_session, world, params):
    headers = headers_for(make_user(db_session, role=UserRole.ADMIN))
    assert client.get(BOM_EXPORT, headers=headers, params=params).status_code == 422
    assert committed_export_rows("bom") == []


@pytest.mark.parametrize("role", [UserRole.SUPERVISOR, UserRole.QUALITY, UserRole.OPERATOR, UserRole.VIEWER])
def test_bom_export_is_admin_manager_only(client, db_session, world, role):
    headers = headers_for(make_user(db_session, role=role))
    assert client.get(BOM_EXPORT, headers=headers, params={"bom_id": world["rev0"].id}).status_code == 403


def test_bom_export_of_another_companys_bom_is_404_and_unaudited(client, db_session, world):
    headers = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=2))
    response = client.get(BOM_EXPORT, headers=headers, params={"bom_id": world["rev0"].id})
    assert response.status_code == 404
    assert committed_export_rows("bom") == []


def test_bom_export_never_writes_a_formula(client, db_session, world):
    world["b"].name = "=HYPERLINK(\"http://example.invalid\")"
    db_session.commit()
    headers = headers_for(make_user(db_session, role=UserRole.ADMIN))
    rows = _csv(client.get(BOM_EXPORT, headers=headers, params={"bom_id": world["rev0"].id}))
    assert all(not row["component_name"].startswith("=") for row in rows)

    response = client.get(BOM_EXPORT, headers=headers, params={"bom_id": world["rev0"].id, "format": "xlsx"})
    sheet = load_workbook(io.BytesIO(response.content)).active
    names = [cell for row in sheet.iter_rows(min_row=2) for cell in row if cell.value == world["b"].name]
    assert names and all(cell.data_type == "s" for cell in names)


# --------------------------------------------------------------------------- change log by revision


def test_change_log_sheet_lays_out_the_requested_revisions_bom(db_session, world):
    rev0 = load_change_log_sheet(db_session, 1, world["a"], revision="0")
    assert ("2", 1.0) in [(line.find_number, line.quantity) for line in rev0.lines]
    rev1 = load_change_log_sheet(db_session, 1, world["a"], revision="1")
    assert "3" in [line.find_number for line in rev1.lines] and "2" not in [line.find_number for line in rev1.lines]
    # No BOM carries the label: the active BOM, as before.
    unknown = load_change_log_sheet(db_session, 1, world["a"], revision="Z")
    assert [line.find_number for line in unknown.lines] == [line.find_number for line in rev1.lines]
