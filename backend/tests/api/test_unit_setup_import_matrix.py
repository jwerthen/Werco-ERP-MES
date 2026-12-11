"""Unit Setup (Unit Change Log PR 4b): the brief's backend test matrix, rows not already pinned.

``test_unit_setup_import.py`` (written with the implementation) carries the happy paths. This file
adds the edges of each matrix row:

* line numbers / mapping -- a drawing BOM with a separate PART NO column, ``18a`` / ``29-2`` reaching the AI preview with
  an explicit find number beside them, numeric-string line numbers kept as a sequence;
* numbering -- case-insensitive duplicate find #, consumables and client-numbered hardware not
  drawing-numbered, two identical bolts in one payload binding one shared part, splice defaults
  and overrides (``""`` = none, a wrong group 422 with nothing written), no toggle = client numbers;
* existing parts -- another tenant's same-numbered part is never reused or touched, a soft-deleted
  part is refused, a flagged customer-supplied part is reused, an existing assembly for another
  customer is 409, an alias bind is listed on commit too;
* customer-supplied -- the existing-unflagged 422 also fires on ``dry_run``; a create is
  audited with the drawing/find context;
* re-run -- a deleted BOM keeps the 400, every non-draft status is 409, every line needs a find #,
  part drift is warned and never applied, an assembly with no BOM yet gets one, a failed audit on
  the reconcile rolls the append back, a re-run dry run writes nothing;
* regression -- ``bom_extraction`` is 1.1.0 end to end (registry, lock, CHANGELOG, the request
  actually sent), ``po_extraction`` untouched.

Fictitious data only (public repo): unit ``TU-1000-A``, drawing ``ZZ-100-TEST-A``, customer
"Acme Test Co".
"""

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.customer import Customer
from app.models.part import Part
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from app.services.import_service import XLSX_MEDIA_TYPE
from tests.api.kiosk_test_helpers import COMPANY_A, COMPANY_B, ensure_company, make_user, user_headers

COMMIT_URL = "/api/v1/bom/import/commit"
PREVIEW_URL = "/api/v1/bom/import/preview"
DRAWING = "ZZ-100-TEST-A"
UNIT = "TU-1000-A"


def _headers(db: Session, role: UserRole = UserRole.MANAGER, company_id: int = COMPANY_A) -> dict:
    return user_headers(make_user(db, role=role, company_id=company_id))


def _customer(db: Session, *, company_id: int = COMPANY_A, name: str = "Acme Test Co") -> Customer:
    ensure_company(db, company_id)
    customer = Customer(name=name, company_id=company_id)
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


def _part(db: Session, number: str, **fields: Any) -> Part:
    company_id = fields.pop("company_id", COMPANY_A)
    ensure_company(db, company_id)
    part = Part(
        part_number=number,
        name=fields.pop("name", number),
        part_type=fields.pop("part_type", "manufactured"),
        unit_of_measure="each",
        company_id=company_id,
        **fields,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _payload(items: List[Dict[str, Any]], customer_id: Optional[int] = None, **flags: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "document_type": "bom",
        "assembly": {
            "part_number": UNIT,
            "name": "TEST UNIT",
            "revision": "0",
            "drawing_number": DRAWING,
            "customer_id": customer_id,
        },
        "items": items,
        "number_components_from_drawing": True,
    }
    payload.update(flags)
    return payload


def _base_items() -> List[Dict[str, Any]]:
    return [
        {"find_number": "2", "name": "BASE PLATE", "description": "PL 0.25", "quantity": 1},
        {"find_number": "29-1", "name": "RAIL", "description": "RAIL PIECE", "quantity": 2},
    ]


def _counts(db: Session) -> tuple:
    db.expire_all()
    return (db.query(Part).count(), db.query(BOM).count(), db.query(BOMItem).count(), db.query(AuditLog).count())


def _parts(db: Session, company_id: int = COMPANY_A) -> Dict[str, Part]:
    db.expire_all()
    return {p.part_number: p for p in db.query(Part).filter(Part.company_id == company_id).all()}


def _lines(db: Session) -> Dict[str, BOMItem]:
    db.expire_all()
    return {line.find_number: line for line in db.query(BOMItem).all()}


# ---------------------------------------------------------------------------
# Line numbers and mapping
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_excel_drawing_bom_with_a_part_no_column_maps_each_header_once(client: TestClient, db_session: Session):
    """ITEM NO. | PART NO | QTY | SHEET DETAIL | PART NAME | MATERIAL | DESCRIPTION: PART NO is the part
    number, PART NAME the name, SHEET DETAIL nothing, and item numbers survive as find numbers."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["ITEM NO.", "PART NO", "QTY", "SHEET DETAIL", "PART NAME", "MATERIAL", "DESCRIPTION"])
    sheet.append([2, "ZZ-PN-2", 1, "D1", "BASE PLATE", "A36", "PL 0.25 X 10 X 20"])
    sheet.append(["18a", "", 4, "D2", "GUSSET", "A36", "PL 0.25"])
    sheet.append(["29-2", None, 2, "D3", "RAIL", "6061", "RAIL PIECE"])
    out = io.BytesIO()
    workbook.save(out)
    resp = client.post(
        PREVIEW_URL,
        headers=_headers(db_session),
        files={"file": ("bom.xlsx", io.BytesIO(out.getvalue()), XLSX_MEDIA_TYPE)},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    items = resp.json()["items"]
    assert [(i["find_number"], i["name"], i["material"], i["description"]) for i in items] == [
        ("2", "BASE PLATE", "A36", "PL 0.25 X 10 X 20"),
        ("18a", "GUSSET", "A36", "PL 0.25"),
        ("29-2", "RAIL", "6061", "RAIL PIECE"),
    ]
    assert items[0]["part_number"] == "ZZ-PN-2"
    assert [i["quantity"] for i in items] == [1, 4, 2]
    mapping = resp.json()["suggested_mapping"]
    assert 3 not in mapping.values(), "SHEET DETAIL must not be mapped to any field"
    assert (mapping["find_number"], mapping["part_number"], mapping["name"]) == (0, 1, 4)


@pytest.mark.api
@pytest.mark.requires_db
def test_legacy_commit_keeps_a_numeric_string_line_number_as_the_sequence(client: TestClient, db_session: Session):
    """ "40" / "50.0" are still a sequence number; only a non-integer item # moves to find #."""
    resp = client.post(
        COMMIT_URL,
        headers=_headers(db_session),
        json={
            "document_type": "bom",
            "assembly": {"part_number": UNIT, "revision": "A"},
            "items": [
                {"line_number": "40", "part_number": "ZZ-P-40", "description": "TAB", "item_type": "make"},
                {"line_number": "50.0", "part_number": "ZZ-P-50", "description": "TAB", "item_type": "make"},
                {"line_number": "18a", "part_number": "ZZ-P-18", "description": "GUSSET", "item_type": "make"},
            ],
        },
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    db_session.expire_all()
    lines = sorted((line.item_number, line.find_number) for line in db_session.query(BOMItem))
    # The stated sequences are kept; the non-integer row gets the next free sequence (never 18).
    assert lines == [(40, None), (50, None), (60, "18a")]


# ---------------------------------------------------------------------------
# Numbering
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_duplicate_find_number_is_case_insensitive(client: TestClient, db_session: Session):
    before = _counts(db_session)
    items = [{"find_number": "18a"}, {"find_number": "18A"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "more than once" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_duplicate_find_number_is_refused_on_a_dry_run_too(client: TestClient, db_session: Session):
    items = [{"find_number": "2"}, {"find_number": "2"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items, dry_run=True))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text


@pytest.mark.api
@pytest.mark.requires_db
def test_assembly_part_number_over_100_is_422(client: TestClient, db_session: Session):
    payload = _payload(_base_items())
    payload["assembly"]["part_number"] = "U" * 101
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=payload)
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "longer than 100" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_hardware_and_consumables_are_never_drawing_numbered(client: TestClient, db_session: Session):
    """Q2: shared Werco numbers. A client hardware number is kept; a blank one is generated."""
    items = [
        {"find_number": "2", "description": "PL 0.25", "name": "PLATE"},
        {"find_number": "40", "description": "HEX BOLT 1/2-13 X 2", "line_type": "hardware", "part_number": "ZZ-HW-1"},
        {"find_number": "41", "description": "HEX NUT 1/2-13", "line_type": "hardware"},
        {"find_number": "42", "description": "PAINT PRIMER GRAY", "line_type": "consumable"},
        {"find_number": "43-1", "description": "FLAT WASHER 1/2", "line_type": "hardware"},
    ]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    parts = _parts(db_session)
    for find in ("40", "41", "42", "43-1"):
        assert f"{DRAWING}-{find}" not in parts, f"find {find} is shared stock and must not be drawing-numbered"
    assert f"{DRAWING}-2" in parts
    lines = _lines(db_session)
    bound = {find: db_session.get(Part, lines[find].component_part_id) for find in ("40", "41", "42", "43-1")}
    assert bound["40"].part_number == "ZZ-HW-1"
    for find in ("40", "41", "42", "43-1"):
        part = bound[find]
        assert part.drawing_number is None and part.customer_id is None and part.revision == "A"
        assert lines[find].item_type == "buy"
    assert lines["43-1"].splice_group is None, "a shared line never gets a defaulted splice group"


@pytest.mark.api
@pytest.mark.requires_db
def test_same_bolt_twice_in_one_unit_binds_one_shared_part(client: TestClient, db_session: Session):
    items = [
        {"find_number": "40", "description": "HEX BOLT 1/2-13 X 2", "line_type": "hardware", "quantity": 4},
        {"find_number": "44", "description": "HEX BOLT 1/2-13 X 2", "line_type": "hardware", "quantity": 2},
    ]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    lines = _lines(db_session)
    assert lines["40"].component_part_id == lines["44"].component_part_id
    assert db_session.query(Part).filter(Part.part_type == "hardware").count() == 1


@pytest.mark.api
@pytest.mark.requires_db
def test_splice_group_defaults_overrides_and_blank(client: TestClient, db_session: Session):
    items = [
        {"find_number": "29-1", "description": "RAIL PIECE"},
        {"find_number": "29-2", "description": "RAIL PIECE", "splice_group": "29"},
        {"find_number": "31-1", "description": "CUT PIECE", "splice_group": ""},  # cut-list piece, no group
        {"find_number": "18a", "description": "GUSSET"},  # no '-' -> no group
    ]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    lines = _lines(db_session)
    assert {f: lines[f].splice_group for f in lines} == {"29-1": "29", "29-2": "29", "31-1": None, "18a": None}
    assert {f"{DRAWING}-29-1", f"{DRAWING}-29-2", f"{DRAWING}-31-1", f"{DRAWING}-18a"} <= set(_parts(db_session))


@pytest.mark.api
@pytest.mark.requires_db
def test_wrong_splice_group_is_422_and_writes_nothing(client: TestClient, db_session: Session):
    items = [{"find_number": "2", "description": "PLATE"}, {"find_number": "29-1", "splice_group": "30"}]
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "splice group '30'" in resp.json()["detail"]
    assert _counts(db_session) == before, "the parts created before the refused line must roll back"


@pytest.mark.api
@pytest.mark.requires_db
def test_unit_setup_without_drawing_numbering_uses_client_numbers(client: TestClient, db_session: Session):
    """``unit_setup`` without the numbering toggle: client numbers, blank item type = make."""
    items = [
        {"find_number": "2", "part_number": "ZZ-CLIENT-2", "description": "PLATE"},
        {"find_number": "3", "description": "TAB"},
    ]
    payload = _payload(items, unit_setup=True)
    payload["number_components_from_drawing"] = False
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=payload)
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    parts = _parts(db_session)
    assert "ZZ-CLIENT-2" in parts and f"{DRAWING}-2" not in parts
    assert any("missing part number" in w for w in resp.json()["warnings"])
    assert all(line.item_type == "make" for line in _lines(db_session).values())


# ---------------------------------------------------------------------------
# Existing parts
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_another_tenants_same_numbered_part_is_never_reused_or_touched(client: TestClient, db_session: Session):
    foreign = _part(db_session, f"{DRAWING}-2", name="FOREIGN", company_id=COMPANY_B, revision="Q")
    foreign_assy = _part(db_session, UNIT, name="FOREIGN UNIT", company_id=COMPANY_B, part_type="assembly")
    plan = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(_base_items(), dry_run=True))
    assert plan.status_code == status.HTTP_200_OK, plan.text
    assert plan.json()["reused_parts"] == [], "a dry run must not list another company's parts"
    assert "FOREIGN" not in plan.text

    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(_base_items()))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    ours = _parts(db_session)[f"{DRAWING}-2"]
    assert ours.id != foreign.id and ours.company_id == COMPANY_A
    db_session.expire_all()
    assert (db_session.get(Part, foreign.id).name, db_session.get(Part, foreign.id).revision) == ("FOREIGN", "Q")
    assert db_session.query(BOM).filter(BOM.part_id == foreign_assy.id).count() == 0
    assert all(line.company_id == COMPANY_A for line in db_session.query(BOMItem))
    assert all(
        row.company_id == COMPANY_A for row in db_session.query(AuditLog) if row.resource_type in {"part", "bom"}
    )


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize("which", ["component", "assembly"])
def test_soft_deleted_part_is_refused_not_resurrected(client: TestClient, db_session: Session, which):
    number = f"{DRAWING}-2" if which == "component" else UNIT
    deleted = _part(db_session, number)
    deleted.soft_delete(None)
    db_session.commit()
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(_base_items()))
    assert resp.status_code == status.HTTP_400_BAD_REQUEST, resp.text
    assert number in resp.json()["detail"]
    assert _counts(db_session) == before
    db_session.expire_all()
    assert db_session.get(Part, deleted.id).is_deleted is True


@pytest.mark.api
@pytest.mark.requires_db
def test_existing_flagged_customer_supplied_part_is_reused(client: TestClient, db_session: Session):
    customer = _customer(db_session)
    existing = _part(
        db_session,
        f"{DRAWING}-5",
        part_type="purchased",
        customer_supplied=True,
        customer_id=customer.id,
        customer_name=customer.name,
        drawing_number=DRAWING,
        revision="0",
    )
    items = [{"find_number": "5", "description": "PANEL", "customer_supplied": True}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items, customer.id))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    body = resp.json()
    assert body["created_parts"] == 1, "only the assembly is created"
    (reused,) = [r for r in body["reused_parts"] if r["find_number"] == "5"]
    assert (reused["part_id"], reused["customer_supplied"], reused["conflict"]) == (existing.id, True, None)
    line = db_session.query(BOMItem).one()
    assert (line.component_part_id, line.sourcing, line.item_type) == (existing.id, "customer_supplied", "buy")


@pytest.mark.api
@pytest.mark.requires_db
def test_existing_assembly_for_another_customer_is_409(client: TestClient, db_session: Session):
    ours = _customer(db_session)
    other = _customer(db_session, name="Other Test Co")
    _part(db_session, UNIT, part_type="assembly", customer_id=other.id, customer_name=other.name)
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(_base_items(), ours.id))
    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    assert "Assembly" in resp.json()["detail"] and "Other Test Co" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_alias_bind_is_listed_on_the_real_commit(client: TestClient, db_session: Session):
    from app.models.part_number_alias import PartNumberAlias, normalize_alias_key

    renamed = _part(db_session, "ZZ-NEW-HW", part_type="hardware")
    db_session.add(
        PartNumberAlias(
            company_id=COMPANY_A,
            part_id=renamed.id,
            alias_number="ZZ-OLD-HW",
            alias_number_key=normalize_alias_key("ZZ-OLD-HW"),
            reason="test renumber",
        )
    )
    db_session.commit()
    items = [{"find_number": "40", "part_number": "ZZ-OLD-HW", "line_type": "hardware", "description": "BOLT"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    (reused,) = [r for r in resp.json()["reused_parts"] if r["role"] == "component"]
    assert (reused["part_id"], reused["matched_alias"]) == (renamed.id, "ZZ-OLD-HW")
    assert db_session.query(BOMItem).one().component_part_id == renamed.id
    assert db_session.query(Part).filter(Part.part_number == "ZZ-OLD-HW").count() == 0


# ---------------------------------------------------------------------------
# Customer-supplied (D7)
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_customer_supplied_onto_an_existing_unflagged_part_is_422_on_dry_run(client: TestClient, db_session: Session):
    _part(db_session, f"{DRAWING}-5")
    items = [{"find_number": "5", "description": "PANEL", "customer_supplied": True}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items, dry_run=True))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "not flagged customer-supplied" in resp.json()["detail"]


@pytest.mark.api
@pytest.mark.requires_db
def test_customer_supplied_create_audit_carries_the_unit_context(client: TestClient, db_session: Session):
    customer = _customer(db_session)
    items = [{"find_number": "5", "name": "CUST PANEL", "description": "PANEL", "customer_supplied": True}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items, customer.id))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    part = _parts(db_session)[f"{DRAWING}-5"]
    assert (part.customer_supplied, part.customer_id, part.drawing_number) == (True, customer.id, DRAWING)
    row = db_session.query(AuditLog).filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id).one()
    assert row.action == "CREATE"
    assert {k: row.extra_data.get(k) for k in ("source", "drawing_number", "find_number", "customer_supplied")} == {
        "source": "unit_setup",
        "drawing_number": DRAWING,
        "find_number": "5",
        "customer_supplied": True,
    }
    assert row.company_id == COMPANY_A


@pytest.mark.api
@pytest.mark.requires_db
def test_customer_supplied_line_with_in_house_sourcing_is_422_and_writes_nothing(
    client: TestClient, db_session: Session
):
    items = [{"find_number": "5", "description": "PANEL", "customer_supplied": True, "sourcing": "in_house"}]
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_payload(items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert _counts(db_session) == before


# ---------------------------------------------------------------------------
# Re-run (reconcile)
# ---------------------------------------------------------------------------


def _first_run(client: TestClient, headers: dict) -> None:
    resp = client.post(COMMIT_URL, headers=headers, json=_payload(_base_items()))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize("bom_status", ["released", "obsolete"])
def test_rerun_onto_any_non_draft_bom_is_409(client: TestClient, db_session: Session, bom_status):
    headers = _headers(db_session)
    _first_run(client, headers)
    bom = db_session.query(BOM).one()
    bom.status = bom_status
    db_session.commit()
    before = _counts(db_session)
    items = _base_items() + [{"find_number": "50", "description": "COVER"}]
    for dry_run in (True, False):
        resp = client.post(
            COMMIT_URL, headers=headers, json=_payload(items, reconcile_existing_draft=True, dry_run=dry_run)
        )
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "unrelease" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_onto_a_deleted_bom_keeps_the_400(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    _first_run(client, headers)
    bom = db_session.query(BOM).one()
    bom.soft_delete(None)
    db_session.commit()
    before = _counts(db_session)
    items = _base_items() + [{"find_number": "50", "description": "COVER"}]
    resp = client.post(COMMIT_URL, headers=headers, json=_payload(items, reconcile_existing_draft=True))
    assert resp.status_code == status.HTTP_400_BAD_REQUEST, resp.text
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_needs_a_find_number_on_every_line(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    _first_run(client, headers)
    before = _counts(db_session)
    items = _base_items() + [{"description": "NO FIND", "line_type": "hardware"}]
    resp = client.post(COMMIT_URL, headers=headers, json=_payload(items, reconcile_existing_draft=True))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "every line needs one" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_warns_on_part_drift_and_never_rebinds_or_deletes(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    _first_run(client, headers)
    before = {(f, line.component_part_id, line.quantity, line.item_number) for f, line in _lines(db_session).items()}
    # find 2 now names a hardware part number -> it would bind a different part: warned, not applied.
    # find 29-1 is omitted from the re-run payload entirely: the line must NOT be deleted.
    items = [{"find_number": "2", "part_number": "ZZ-HW-9", "line_type": "hardware", "description": "BOLT"}]
    resp = client.post(COMMIT_URL, headers=headers, json=_payload(items, reconcile_existing_draft=True))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    body = resp.json()
    assert (body["created_bom_items"], body["skipped_find_numbers"]) == (0, ["2"])
    assert any("already on the BOM as" in w and "ZZ-HW-9" in w for w in body["warnings"])
    after = {(f, line.component_part_id, line.quantity, line.item_number) for f, line in _lines(db_session).items()}
    assert after == before
    assert "ZZ-HW-9" not in _parts(db_session), "a skipped line must not create the part it names"


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_onto_an_assembly_without_a_bom_creates_one(client: TestClient, db_session: Session):
    existing = _part(db_session, UNIT, part_type="assembly", drawing_number=DRAWING, revision="0")
    resp = client.post(
        COMMIT_URL, headers=_headers(db_session), json=_payload(_base_items(), reconcile_existing_draft=True)
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    bom = db_session.query(BOM).one()
    assert (bom.part_id, bom.status) == (existing.id, "draft")
    row = db_session.query(AuditLog).filter(AuditLog.resource_type == "bom").one()
    assert row.action == "CREATE" and row.extra_data["source"] == "unit_setup"


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_dry_run_reports_and_writes_nothing(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    _first_run(client, headers)
    bom_id = db_session.query(BOM).one().id
    before = _counts(db_session)
    items = _base_items() + [{"find_number": "50", "description": "COVER"}]
    resp = client.post(COMMIT_URL, headers=headers, json=_payload(items, reconcile_existing_draft=True, dry_run=True))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert (body["dry_run"], body["bom_id"], body["skipped_find_numbers"]) == (True, bom_id, ["2", "29-1"])
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_failed_audit_rolls_the_append_back(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    headers = _headers(db_session)
    _first_run(client, headers)
    before = _counts(db_session)

    def _fail(self, action, resource_type, **kwargs):
        raise AuditWriteError("down")

    monkeypatch.setattr(AuditService, "log_required", _fail)
    items = _base_items() + [{"find_number": "50", "description": "COVER"}]
    resp = client.post(COMMIT_URL, headers=headers, json=_payload(items, reconcile_existing_draft=True))
    assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, resp.text
    assert _counts(db_session) == before
    assert "50" not in _lines(db_session)


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_is_tenant_scoped(client: TestClient, db_session: Session):
    """Company B re-running the same unit number never sees or appends to company A's BOM."""
    _first_run(client, _headers(db_session))
    a_lines = _counts(db_session)[2]
    items = _base_items() + [{"find_number": "50", "description": "COVER"}]
    resp = client.post(
        COMMIT_URL,
        headers=_headers(db_session, company_id=COMPANY_B),
        json=_payload(items, reconcile_existing_draft=True),
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    assert resp.json()["skipped_find_numbers"] == [], "company A's lines must not count as already on the BOM"
    db_session.expire_all()
    assert db_session.query(BOMItem).filter(BOMItem.company_id == COMPANY_A).count() == a_lines
    assert db_session.query(BOMItem).filter(BOMItem.company_id == COMPANY_B).count() == 3


# ---------------------------------------------------------------------------
# Regression: the prompt version
# ---------------------------------------------------------------------------

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "app" / "services" / "prompts"


@pytest.mark.unit
def test_bom_extraction_prompt_is_1_1_0_and_po_extraction_is_untouched():
    from app.services.prompts import BOM_EXTRACTION_PROMPT, BOM_EXTRACTION_SCHEMA, PO_EXTRACTION_PROMPT

    assert BOM_EXTRACTION_PROMPT.version == "1.1.0"
    assert PO_EXTRACTION_PROMPT.version == "1.0.0"
    item_schema = json.loads(BOM_EXTRACTION_SCHEMA)["items"][0]
    assert {"find_number", "name", "material", "line_number"} <= set(item_schema)
    assert item_schema["find_number"].startswith("string")
    assert item_schema["line_number"].startswith("integer or null")

    lock = json.loads((_PROMPTS_DIR / "prompt_lock.json").read_text())
    history = lock["prompts"]["bom_extraction"]
    assert [entry["version"] for entry in history][-2:] == ["1.0.0", "1.1.0"]
    assert lock["prompts"]["po_extraction"][-1]["version"] == "1.0.0"
    assert "`bom_extraction` 1.0.0 → **1.1.0**" in (_PROMPTS_DIR / "CHANGELOG.md").read_text()


@pytest.mark.unit
def test_bom_extraction_request_sends_the_1_1_0_schema_and_version(monkeypatch: pytest.MonkeyPatch):
    from app.services import llm_service

    captured: Dict[str, Any] = {}

    def _fake_run(context, **kwargs):
        captured.update(kwargs, task=context.task)
        return SimpleNamespace(
            text=json.dumps({"document_type": "bom", "items": [{"find_number": "18a", "name": "GUSSET"}]}),
            model="test-model",
            tier="test",
            model_selection_reason="test",
            prompt_version=kwargs["prompt_version"],
        )

    monkeypatch.setattr(llm_service, "run_llm_task", _fake_run)
    result = llm_service.extract_bom_data_with_llm("ITEM NO  PART NAME\n18a  GUSSET", company_id=COMPANY_A)
    assert captured["task"] == "bom_extraction"
    assert captured["prompt_version"] == "1.1.0"
    user_text = captured["messages"][0]["content"]
    assert '"find_number": "string or null' in user_text and '"name": "string or null' in user_text
    assert "exactly as printed (18a, 29-2)" in user_text
    assert result["_extraction_metadata"]["prompt_version"] == "1.1.0"
    assert result["items"][0]["find_number"] == "18a"
