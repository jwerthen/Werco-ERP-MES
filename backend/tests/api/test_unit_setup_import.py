"""Unit Setup wizard: the BOM import extensions (Unit Change Log PR 4b).

Fictitious data only (public repo): unit ``TU-1000-A``, drawing ``ZZ-100-TEST-A``, customer
"Acme Test Co", find numbers 2, 18a, 29-1, 29-2.

Covers:

* the three ``int(line_number)`` sites (AI preview, review commit, one-shot) no longer 500 on
  an item number like ``18a`` / ``29-2`` -- it is kept as the find number;
* the header mapping on a drawing-BOM-shaped header (exact before substring, no "part" trap);
* ``{drawing}-{find}`` numbering incl. splice pieces; hardware NOT numbered (shared, Q2);
* duplicate find # / over-long number / missing drawing -> 422, nothing written;
* an existing part reused unchanged and listed; customer / drawing mismatch -> 409;
* customer-supplied NEW part created + audited (D7); an existing unflagged part keeps the 422;
* re-run onto a draft appends only; a released BOM is 409; no reconcile flag keeps the 400;
* required audit: a failed audit row rolls the whole setup back (503);
* ``dry_run`` writes nothing;
* the legacy commit (no unit-setup field) keeps the pre-4b audit rows, revisions, item-type
  defaults and refusals (pinned against the 003e55cf importer).
"""

import io
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy.orm import Session

from app.api.endpoints.bom import _items_from_table, _suggest_mapping
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.customer import Customer
from app.models.part import Part
from app.models.user import UserRole
from app.schemas.bom_import import BOMImportItem, parse_line_number
from app.services.audit_service import AuditService, AuditWriteError
from app.services.bom_import_service import unit_component_part_number
from app.services.import_service import XLSX_MEDIA_TYPE
from tests.api.kiosk_test_helpers import COMPANY_A, COMPANY_B, ensure_company, make_user, user_headers

COMMIT_URL = "/api/v1/bom/import/commit"
DRAWING = "ZZ-100-TEST-A"
UNIT = "TU-1000-A"


def _headers(db: Session, role: UserRole = UserRole.MANAGER) -> dict:
    return user_headers(make_user(db, role=role))


def _customer(db: Session, *, company_id: int = COMPANY_A, name: str = "Acme Test Co") -> Customer:
    ensure_company(db, company_id)
    customer = Customer(name=name, company_id=company_id)
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


def _part(db: Session, number: str, **fields: Any) -> Part:
    part = Part(
        part_number=number,
        name=fields.pop("name", number),
        part_type=fields.pop("part_type", "manufactured"),
        unit_of_measure="each",
        company_id=fields.pop("company_id", COMPANY_A),
        **fields,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _items() -> List[Dict[str, Any]]:
    return [
        {"find_number": "2", "name": "BASE PLATE", "description": "PL 0.25 X 10 X 20", "quantity": 1},
        {"find_number": "18a", "name": "GUSSET", "description": "PL 0.25", "quantity": 4, "part_number": "IGNORED-1"},
        {"find_number": "29-1", "name": "RAIL", "description": "RAIL PIECE", "quantity": 2},
        {"find_number": "29-2", "name": "RAIL", "description": "RAIL PIECE", "quantity": 2},
        {
            "find_number": "40",
            "name": "BOLT",
            "description": "HEX BOLT 1/2-13 X 2 GR8",
            "quantity": 8,
            "line_type": "hardware",
        },
    ]


def _unit_payload(customer_id=None, items=None, **flags: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "document_type": "bom",
        "assembly": {
            "part_number": UNIT,
            "name": "TEST UNIT",
            "revision": "0",
            "drawing_number": DRAWING,
            "customer_id": customer_id,
        },
        "items": _items() if items is None else items,
        "number_components_from_drawing": True,
    }
    payload.update(flags)
    return payload


def _parts_by_number(db: Session) -> Dict[str, Part]:
    db.expire_all()
    return {p.part_number: p for p in db.query(Part).filter(Part.company_id == COMPANY_A).all()}


def _counts(db: Session) -> tuple:
    db.expire_all()
    return (db.query(Part).count(), db.query(BOM).count(), db.query(BOMItem).count(), db.query(AuditLog).count())


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw,expected",
    [
        (10, (10, None)),
        ("20", (20, None)),
        (30.0, (30, None)),
        ("40.0", (40, None)),
        ("18a", (None, "18a")),
        ("29-2", (None, "29-2")),
        ("", (None, None)),
        (None, (None, None)),
        (" 7 ", (7, None)),
    ],
)
def test_parse_line_number(raw, expected):
    assert parse_line_number(raw) == expected


@pytest.mark.unit
def test_import_item_moves_a_non_integer_line_number_to_the_find_number():
    item = BOMImportItem(line_number="29-2", part_number="X")
    assert (item.line_number, item.find_number) == (None, "29-2")
    stated = BOMImportItem(line_number="18a", find_number="7")
    assert (stated.line_number, stated.find_number) == (None, "7")
    assert BOMImportItem(line_number=10).line_number == 10


@pytest.mark.unit
def test_unit_component_part_number():
    assert unit_component_part_number(DRAWING, "29-1") == f"{DRAWING}-29-1"
    assert unit_component_part_number(f" {DRAWING} ", " 2 ") == f"{DRAWING}-2"
    for drawing, find in [("", "2"), (DRAWING, ""), (None, "2"), (DRAWING, None)]:
        with pytest.raises(HTTPException) as exc:
            unit_component_part_number(drawing, find)
        assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as exc:
        unit_component_part_number("D" * 98, "29")
    assert exc.value.status_code == 422


# ---------------------------------------------------------------------------
# Header mapping
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_drawing_bom_header_maps_item_no_to_find_number_and_part_name_to_name():
    columns = ["ITEM NO", "QTY", "SHEET DETAIL", "PART NAME", "MATERIAL", "DESCRIPTION"]
    mapping = _suggest_mapping(columns)
    assert mapping["find_number"] == 0
    assert mapping["line_number"] is None
    assert mapping["quantity"] == 1
    assert mapping["name"] == 3
    assert mapping["material"] == 4
    assert mapping["description"] == 5
    assert mapping["part_number"] is None, "PART NAME must not be read as the part number"

    items = _items_from_table(
        columns,
        [["2", "1", "D1", "BASE PLATE", "A36", "PL 0.25"], ["18a", "4", "D2", "GUSSET", "A36", "PL"], ["29-2", "2"]],
        mapping,
    )
    assert [(i.line_number, i.find_number) for i in items] == [(10, "2"), (20, "18a"), (30, "29-2")]
    assert (items[0].name, items[0].material, items[0].description) == ("BASE PLATE", "A36", "PL 0.25")


@pytest.mark.unit
def test_separate_find_column_keeps_item_as_the_line_number():
    mapping = _suggest_mapping(["Item", "Part Number", "Description", "Qty", "Find #", "Sourcing", "Splice Group"])
    assert (mapping["line_number"], mapping["part_number"], mapping["find_number"]) == (0, 1, 4)


@pytest.mark.unit
def test_make_buy_and_part_number_do_not_trap_each_other():
    mapping = _suggest_mapping(["Part Number", "Make/Buy", "Item Type"])
    assert (mapping["part_number"], mapping["item_type"]) == (0, 1)


# ---------------------------------------------------------------------------
# The three int(line_number) sites
# ---------------------------------------------------------------------------


def _stub_llm(monkeypatch: pytest.MonkeyPatch, items: list) -> None:
    monkeypatch.setattr("app.api.endpoints.bom.save_uploaded_document", lambda content, filename: "/tmp/fake.pdf")
    monkeypatch.setattr(
        "app.api.endpoints.bom.extract_text_from_document",
        lambda path: SimpleNamespace(text="BOM document text " * 10, is_ocr=False),
    )
    monkeypatch.setattr(
        "app.api.endpoints.bom.extract_bom_data_with_llm",
        lambda text, is_ocr=False, company_id=None: {
            "document_type": "bom",
            "assembly": {"part_number": UNIT, "name": "TEST UNIT", "revision": "0", "drawing_number": DRAWING},
            "items": items,
            "extraction_confidence": "high",
        },
    )


_AI_ITEMS = [
    {
        "line_number": "18a",
        "part_number": "ZZ-P-1",
        "name": "GUSSET",
        "material": "A36",
        "description": "PL",
        "quantity": 4,
    },
    {"line_number": "29-2", "part_number": "ZZ-P-2", "description": "RAIL", "quantity": 2},
    {"line_number": 30, "find_number": "7", "part_number": "ZZ-P-3", "description": "TAB", "quantity": 1},
]


@pytest.mark.api
@pytest.mark.requires_db
def test_ai_preview_keeps_non_integer_item_numbers_as_find_numbers(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    _stub_llm(monkeypatch, _AI_ITEMS)
    resp = client.post(
        "/api/v1/bom/import/preview",
        headers=_headers(db_session),
        files={"file": ("bom.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    items = resp.json()["items"]
    assert [(i["line_number"], i["find_number"]) for i in items] == [(10, "18a"), (20, "29-2"), (30, "7")]
    assert (items[0]["name"], items[0]["material"]) == ("GUSSET", "A36")


@pytest.mark.api
@pytest.mark.requires_db
def test_one_shot_import_keeps_non_integer_item_numbers(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    _stub_llm(monkeypatch, _AI_ITEMS)
    resp = client.post(
        "/api/v1/bom/import",
        headers=_headers(db_session),
        files={"file": ("bom.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    db_session.expire_all()
    lines = db_session.query(BOMItem).order_by(BOMItem.item_number).all()
    assert [(line.item_number, line.find_number) for line in lines] == [(10, "18a"), (20, "29-2"), (30, "7")]
    assert _parts_by_number(db_session)["ZZ-P-1"].name == "GUSSET"


@pytest.mark.api
@pytest.mark.requires_db
def test_review_commit_accepts_a_non_integer_line_number(client: TestClient, db_session: Session):
    resp = client.post(
        COMMIT_URL,
        headers=_headers(db_session),
        json={
            "document_type": "bom",
            "assembly": {"part_number": UNIT, "revision": "A"},
            "items": [{"line_number": "29-2", "part_number": "ZZ-P-9", "description": "RAIL", "item_type": "make"}],
        },
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    db_session.expire_all()
    line = db_session.query(BOMItem).one()
    assert (line.item_number, line.find_number) == (10, "29-2")


@pytest.mark.api
@pytest.mark.requires_db
def test_excel_preview_of_a_drawing_bom(client: TestClient, db_session: Session):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["ITEM NO", "QTY", "SHEET DETAIL", "PART NAME", "MATERIAL", "DESCRIPTION"])
    sheet.append([2, 1, "D1", "BASE PLATE", "A36", "PL 0.25"])
    sheet.append(["18a", 4, "D2", "GUSSET", "A36", "PL"])
    out = io.BytesIO()
    workbook.save(out)
    resp = client.post(
        "/api/v1/bom/import/preview",
        headers=_headers(db_session),
        files={"file": ("bom.xlsx", io.BytesIO(out.getvalue()), XLSX_MEDIA_TYPE)},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert [(i["find_number"], i["name"]) for i in body["items"]] == [("2", "BASE PLATE"), ("18a", "GUSSET")]


# ---------------------------------------------------------------------------
# Unit Setup commit
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_unit_setup_numbers_components_from_the_drawing(client: TestClient, db_session: Session):
    customer = _customer(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(customer.id))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    body = resp.json()
    assert body["unit_setup"] is True and body["dry_run"] is False

    parts = _parts_by_number(db_session)
    unit = parts[UNIT]
    assert (unit.revision, unit.drawing_number, unit.customer_id, unit.customer_name) == (
        "0",
        DRAWING,
        customer.id,
        "Acme Test Co",
    )
    for find in ("2", "18a", "29-1", "29-2"):
        part = parts[f"{DRAWING}-{find}"]
        assert (part.revision, part.drawing_number, part.customer_id, part.customer_name) == (
            "0",
            DRAWING,
            customer.id,
            "Acme Test Co",
        )
        assert part.part_type == "manufactured", "a blank item type is MAKE in Unit Setup (D1)"
        assert part.customer_supplied is False
    assert parts[f"{DRAWING}-18a"].name == "GUSSET"
    assert "IGNORED-1" not in parts, "a client part number is ignored when numbering from the drawing"

    # Hardware keeps a SHARED number (owner decision Q2): never {drawing}-{find}.
    assert f"{DRAWING}-40" not in parts
    bolt_line = db_session.query(BOMItem).filter(BOMItem.find_number == "40").one()
    bolt = db_session.get(Part, bolt_line.component_part_id)
    assert bolt.part_type == "hardware"
    assert bolt.customer_id is None and bolt.drawing_number is None and bolt.revision == "A"

    bom = db_session.query(BOM).one()
    assert bom.status == "draft"
    lines = {line.find_number: line for line in db_session.query(BOMItem).all()}
    assert (lines["29-1"].splice_group, lines["29-2"].splice_group, lines["2"].splice_group) == ("29", "29", None)
    assert lines["2"].item_type == "make" and lines["40"].item_type == "buy"
    assert [lines[f].item_number for f in ("2", "18a", "29-1", "29-2", "40")] == [10, 20, 30, 40, 50]

    rows = db_session.query(AuditLog).filter(AuditLog.resource_type == "part").all()
    assert len(rows) == 6
    assert all(row.extra_data["source"] == "unit_setup" for row in rows)
    finds = sorted(row.extra_data.get("find_number") or "" for row in rows)
    assert finds == ["", "18a", "2", "29-1", "29-2", "40"]
    bom_row = db_session.query(AuditLog).filter(AuditLog.resource_type == "bom").one()
    assert bom_row.action == "CREATE" and bom_row.extra_data["source"] == "unit_setup"


@pytest.mark.api
@pytest.mark.requires_db
def test_shared_hardware_is_reused_across_units(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    first = client.post(COMMIT_URL, headers=headers, json=_unit_payload())
    assert first.status_code == status.HTTP_201_CREATED, first.text
    second_payload = _unit_payload()
    second_payload["assembly"].update(part_number="TU-2000-A", drawing_number="ZZ-200-TEST-A")
    second = client.post(COMMIT_URL, headers=headers, json=second_payload)
    assert second.status_code == status.HTTP_201_CREATED, second.text
    db_session.expire_all()
    bolts = {line.component_part_id for line in db_session.query(BOMItem).filter(BOMItem.find_number == "40").all()}
    assert len(bolts) == 1, "both units' bolt lines must bind the one shared part"
    assert [r["part_number"] for r in second.json()["reused_parts"] if r["find_number"] == "40"]


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize(
    "items,flags,fragment",
    [
        ([{"find_number": "2"}, {"find_number": "2"}], {}, "more than once"),
        ([{"find_number": "29-1"}, {"find_number": " 29-1 "}], {}, "more than once"),
        ([{"find_number": "X" * 21}], {}, "find number is longer"),
        ([{"find_number": "9" * 20}], {"assembly_drawing": "D" * 85}, "longer than 100"),
        ([{"description": "no find"}], {}, "needs a find number"),
        ([{"find_number": "2"}], {"assembly_drawing": ""}, "drawing number"),
        ([{"find_number": "2"}], {"component_revision": "Rev. 0"}, "component_revision"),
    ],
)
def test_unit_setup_refuses_bad_numbering_and_writes_nothing(
    client: TestClient, db_session: Session, items, flags, fragment
):
    headers = _headers(db_session)
    payload = _unit_payload(items=items)
    if "assembly_drawing" in flags:
        payload["assembly"]["drawing_number"] = flags.pop("assembly_drawing")
    payload.update(flags)
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=headers, json=payload)
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert fragment in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_existing_part_is_reused_unchanged_and_listed(client: TestClient, db_session: Session):
    customer = _customer(db_session)
    existing = _part(db_session, f"{DRAWING}-2", name="HAND MADE", revision="B")
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(customer.id))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    reused = [r for r in resp.json()["reused_parts"] if r["find_number"] == "2"]
    assert reused and reused[0]["part_id"] == existing.id and reused[0]["conflict"] is None
    db_session.expire_all()
    part = db_session.get(Part, existing.id)
    assert (part.name, part.revision, part.customer_id, part.drawing_number) == ("HAND MADE", "B", None, None)
    assert any("not linked to a customer" in w for w in resp.json()["warnings"])
    assert any("revision B" in w for w in resp.json()["warnings"])


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize("mismatch", ["customer", "drawing"])
def test_existing_part_for_another_customer_or_drawing_is_409(client: TestClient, db_session: Session, mismatch):
    ours = _customer(db_session)
    other = _customer(db_session, name="Other Test Co")
    fields = (
        {"customer_id": other.id, "customer_name": other.name}
        if mismatch == "customer"
        else {"drawing_number": "ZZ-999-TEST-A"}
    )
    _part(db_session, f"{DRAWING}-18a", **fields)
    headers = _headers(db_session)

    plan = client.post(COMMIT_URL, headers=headers, json=_unit_payload(ours.id, dry_run=True))
    assert plan.status_code == status.HTTP_200_OK, plan.text
    flagged = [r for r in plan.json()["reused_parts"] if r["conflict"]]
    assert [r["find_number"] for r in flagged] == ["18a"]

    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=headers, json=_unit_payload(ours.id))
    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    assert f"{DRAWING}-18a" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_retired_alias_bind_is_shown(client: TestClient, db_session: Session):
    from app.models.part_number_alias import PartNumberAlias, normalize_alias_key

    renamed = _part(db_session, "ZZ-NEW-1", part_type="hardware")
    db_session.add(
        PartNumberAlias(
            company_id=COMPANY_A,
            part_id=renamed.id,
            alias_number="ZZ-OLD-1",
            alias_number_key=normalize_alias_key("ZZ-OLD-1"),
            reason="test renumber",
        )
    )
    db_session.commit()
    items = [{"find_number": "40", "part_number": "ZZ-OLD-1", "line_type": "hardware", "description": "BOLT"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items, dry_run=True))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    (reused,) = [r for r in resp.json()["reused_parts"] if r["role"] == "component"]
    assert (reused["part_number"], reused["matched_alias"]) == ("ZZ-NEW-1", "ZZ-OLD-1")
    assert any("retired number" in w for w in resp.json()["warnings"])


@pytest.mark.api
@pytest.mark.requires_db
def test_customer_supplied_new_part_is_created_flagged_and_audited(client: TestClient, db_session: Session):
    customer = _customer(db_session)
    items = [{"find_number": "5", "name": "CUST PANEL", "description": "PANEL", "customer_supplied": True}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(customer.id, items=items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    part = _parts_by_number(db_session)[f"{DRAWING}-5"]
    assert part.customer_supplied is True and part.part_type == "purchased"
    line = db_session.query(BOMItem).one()
    assert (line.sourcing, line.item_type) == ("customer_supplied", "buy")
    row = db_session.query(AuditLog).filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id).one()
    assert row.extra_data["customer_supplied"] is True and row.extra_data["source"] == "unit_setup"


@pytest.mark.api
@pytest.mark.requires_db
def test_customer_supplied_onto_an_existing_unflagged_part_keeps_the_422(client: TestClient, db_session: Session):
    existing = _part(db_session, f"{DRAWING}-5")
    items = [{"find_number": "5", "description": "PANEL", "customer_supplied": True}]
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "not flagged customer-supplied" in resp.json()["detail"]
    assert _counts(db_session) == before
    db_session.expire_all()
    assert db_session.get(Part, existing.id).customer_supplied is False


@pytest.mark.api
@pytest.mark.requires_db
def test_outsourced_line_is_bought_and_make_is_refused(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    ok = client.post(
        COMMIT_URL,
        headers=headers,
        json=_unit_payload(items=[{"find_number": "6", "description": "MACHINED HUB", "sourcing": "outsourced"}]),
    )
    assert ok.status_code == status.HTTP_201_CREATED, ok.text
    assert _parts_by_number(db_session)[f"{DRAWING}-6"].part_type == "purchased"

    payload = _unit_payload(items=[{"find_number": "7", "item_type": "make", "sourcing": "outsourced"}])
    payload["assembly"]["part_number"] = "TU-2000-A"
    refused = client.post(COMMIT_URL, headers=headers, json=payload)
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, refused.text


@pytest.mark.api
@pytest.mark.requires_db
def test_foreign_customer_is_404(client: TestClient, db_session: Session):
    foreign = _customer(db_session, company_id=COMPANY_B, name="Foreign Test Co")
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(foreign.id))
    assert resp.status_code == status.HTTP_404_NOT_FOUND, resp.text
    assert "Foreign" not in resp.text
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_dry_run_writes_nothing(client: TestClient, db_session: Session):
    customer = _customer(db_session)
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(customer.id, dry_run=True))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert body["dry_run"] is True and body["assembly_part_id"] is None and body["bom_id"] is None
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_onto_a_draft_appends_only(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    first = client.post(COMMIT_URL, headers=headers, json=_unit_payload())
    assert first.status_code == status.HTTP_201_CREATED, first.text
    db_session.expire_all()
    before_lines = {(line.find_number, line.quantity, line.component_part_id) for line in db_session.query(BOMItem)}

    items = _items()
    items[0]["quantity"] = 3  # drift on an existing line: reported, never applied
    items.append({"find_number": "50", "name": "COVER", "description": "COVER", "quantity": 1})

    # Without the flag the existing BOM is still refused.
    refused = client.post(COMMIT_URL, headers=headers, json=_unit_payload(items=items))
    assert refused.status_code == status.HTTP_400_BAD_REQUEST, refused.text

    resp = client.post(COMMIT_URL, headers=headers, json=_unit_payload(items=items, reconcile_existing_draft=True))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    body = resp.json()
    assert (body["created_bom_items"], body["created_parts"]) == (1, 1)
    assert body["skipped_find_numbers"] == ["2", "18a", "29-1", "29-2", "40"]
    assert any("quantity 1, not 3" in w for w in body["warnings"])
    db_session.expire_all()
    after = {(line.find_number, line.quantity, line.component_part_id) for line in db_session.query(BOMItem)}
    assert before_lines < after and len(after - before_lines) == 1
    appended = db_session.query(BOMItem).filter(BOMItem.find_number == "50").one()
    assert appended.item_number == 60
    update = db_session.query(AuditLog).filter(AuditLog.resource_type == "bom", AuditLog.action == "UPDATE").one()
    assert update.extra_data["added_find_numbers"] == ["50"] and update.extra_data["reconcile"] is True


@pytest.mark.api
@pytest.mark.requires_db
def test_rerun_onto_a_released_bom_is_409(client: TestClient, db_session: Session):
    headers = _headers(db_session)
    assert client.post(COMMIT_URL, headers=headers, json=_unit_payload()).status_code == status.HTTP_201_CREATED
    bom = db_session.query(BOM).one()
    bom.status = "released"
    db_session.commit()
    before = _counts(db_session)
    items = _items() + [{"find_number": "50", "description": "COVER"}]
    resp = client.post(COMMIT_URL, headers=headers, json=_unit_payload(items=items, reconcile_existing_draft=True))
    assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
    assert f"/bom/{bom.id}/unrelease" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
def test_failed_required_audit_rolls_the_whole_setup_back(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    def _fail(self, action, resource_type, **kwargs):
        raise AuditWriteError("down")

    monkeypatch.setattr(AuditService, "log_required", _fail)
    headers = _headers(db_session)
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=headers, json=_unit_payload())
    assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, resp.text
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER, UserRole.QUALITY])
def test_unit_setup_gate_is_unchanged(client: TestClient, db_session: Session, role):
    resp = client.post(COMMIT_URL, headers=_headers(db_session, role), json=_unit_payload())
    assert resp.status_code == status.HTTP_403_FORBIDDEN


# ---------------------------------------------------------------------------
# Flag off: the legacy commit is unchanged
# ---------------------------------------------------------------------------

_LEGACY_PAYLOAD = {
    "document_type": "bom",
    "assembly": {"part_number": "ZZ-LEG-ASSY", "name": "Legacy Assy", "revision": "c", "drawing_number": "ZZ-LEG-D"},
    "items": [
        {"line_number": 10, "part_number": "ZZ-LEG-1", "description": "Plate", "quantity": 2, "unit_of_measure": "ea"},
        {"line_number": 20, "part_number": "ZZ-LEG-2", "description": "Hex bolt 1/2-13 x 2", "quantity": 4},
        {"part_number": "ZZ-LEG-3", "description": "Weldment assy", "item_type": "make", "find_number": "7-1"},
        {"line_number": 40, "description": "Hex nut 1/2-13", "quantity": 4},
    ],
}

# Pinned from the pre-4b importer (verified against the 003e55cf code): revision "A" on created
# components, blank item type = buy, keyword line types, best-effort ``bom_import`` audit rows.
_LEGACY_EXPECTED = {
    "response": {
        "document_type": "bom",
        "created_parts": 5,
        "created_bom_items": 4,
        "extraction_confidence": "medium",
    },
    "parts": [
        ("FST-NUT-0.5-13", "A", "Hex nut 1/2-13", "hardware", "each", None),
        ("ZZ-LEG-1", "A", "Plate", "purchased", "each", None),
        ("ZZ-LEG-2", "A", "Hex bolt 1/2-13 x 2", "hardware", "each", None),
        ("ZZ-LEG-3", "A", "Weldment assy", "assembly", "each", None),
        ("ZZ-LEG-ASSY", "c", "Legacy Assy", "assembly", "each", "ZZ-LEG-D"),
    ],
    # PR 12a: the BOM label is stored normalized (upper-cased); the assembly PART keeps "c" as before.
    "bom": ("C", "draft"),
    "lines": [
        (10, 2.0, "buy", "component", "each", None, "in_house", None),
        (20, 4.0, "buy", "hardware", "each", None, "in_house", None),
        (30, 1.0, "make", "component", "each", "7-1", "in_house", None),
        (40, 4.0, "buy", "hardware", "each", None, "in_house", None),
    ],
    "audit": [
        ("CREATE", "part", "ZZ-LEG-ASSY", {"source": "bom_import"}),
        ("CREATE", "part", "ZZ-LEG-1", {"source": "bom_import"}),
        ("CREATE", "part", "ZZ-LEG-2", {"source": "bom_import"}),
        ("CREATE", "part", "ZZ-LEG-3", {"source": "bom_import"}),
        ("CREATE", "part", "FST-NUT-0.5-13", {"source": "bom_import"}),
        (
            "CREATE",
            "bom",
            "ZZ-LEG-ASSY BOM rev C",
            {
                "source": "bom_import",
                "item_count": 4,
                "component_part_numbers": ["ZZ-LEG-1", "ZZ-LEG-2", "ZZ-LEG-3", "FST-NUT-0.5-13"],
            },
        ),
    ],
}


def _legacy_snapshot(db: Session, body: dict) -> dict:
    db.expire_all()
    parts = sorted(
        (
            p.part_number,
            p.revision,
            p.name,
            str(getattr(p.part_type, "value", p.part_type)),
            str(getattr(p.unit_of_measure, "value", p.unit_of_measure)),
            p.drawing_number,
        )
        for p in db.query(Part).all()
    )
    bom = db.query(BOM).one()
    lines = [
        (
            line.item_number,
            line.quantity,
            line.item_type,
            line.line_type,
            line.unit_of_measure,
            line.find_number,
            line.sourcing,
            line.splice_group,
        )
        for line in db.query(BOMItem).order_by(BOMItem.item_number)
    ]
    audit = [
        (row.action, row.resource_type, row.resource_identifier, row.extra_data)
        for row in db.query(AuditLog).order_by(AuditLog.id)
        if row.resource_type in {"part", "bom"}
    ]
    return {
        "response": {key: body[key] for key in _LEGACY_EXPECTED["response"]},
        "parts": parts,
        "bom": (bom.revision, bom.status),
        "lines": lines,
        "audit": audit,
    }


@pytest.mark.api
@pytest.mark.requires_db
def test_flag_off_commit_is_byte_identical_to_the_legacy_importer(client: TestClient, db_session: Session):
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_LEGACY_PAYLOAD)
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    body = resp.json()
    assert body["unit_setup"] is False and body["reused_parts"] == [] and body["skipped_find_numbers"] == []
    assert body["warnings"] == ["Line 40: missing part number; generated automatically."]
    assert _legacy_snapshot(db_session, body) == _LEGACY_EXPECTED
    db_session.expire_all()
    assert all(not p.customer_supplied and p.customer_id is None for p in db_session.query(Part))


@pytest.mark.api
@pytest.mark.requires_db
def test_legacy_dry_run_lists_reused_parts_and_writes_nothing(client: TestClient, db_session: Session):
    existing = _part(db_session, "ZZ-LEG-1")
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json={**_LEGACY_PAYLOAD, "dry_run": True})
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert body["dry_run"] is True and body["unit_setup"] is False
    assert [(r["part_id"], r["requested_number"]) for r in body["reused_parts"]] == [(existing.id, "ZZ-LEG-1")]
    assert _counts(db_session) == before


# ---------------------------------------------------------------------------
# Review fixes: shared lines never customer-supplied, never a one-off / no-detail number;
# a stated customer-supplied sourcing flags a NEW part; the promotion row is required evidence
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize(
    "line",
    [
        {"line_type": "hardware", "description": "HEX BOLT 1/2-13 X 2 GR8", "customer_supplied": True},
        {"line_type": "consumable", "description": "PAINT PRIMER GRAY", "sourcing": "customer_supplied"},
        {"line_type": "hardware", "description": "HEX BOLT 1/2-13 X 2 GR8", "sourcing": "Customer Furnished"},
    ],
)
def test_shared_line_cannot_be_customer_supplied(client: TestClient, db_session: Session, line):
    """A shared Werco number serves every customer; flagging it would kill MRP demand shop-wide."""
    items = [{"find_number": "2", "description": "PLATE"}, {"find_number": "40", "quantity": 4, **line}]
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "cannot be customer-supplied" in resp.json()["detail"]
    assert _counts(db_session) == before


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize(
    "line_type,description",
    [("hardware", ""), ("hardware", "SPRING"), ("consumable", "PRIMER GRAY")],
)
def test_shared_line_without_a_specific_number_is_422(client: TestClient, db_session: Session, line_type, description):
    """No AUTO-<timestamp> one-off per unit, and no merging every unknown item onto HDW-HDW / CNS."""
    items = [{"find_number": "40", "name": "ITEM", "description": description, "line_type": line_type}]
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "Give it a part number or pick an existing part" in resp.json()["detail"]
    assert _counts(db_session) == before
    dry = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items, dry_run=True))
    assert dry.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, dry.text


@pytest.mark.api
@pytest.mark.requires_db
def test_shared_line_with_a_stated_part_number_is_accepted(client: TestClient, db_session: Session):
    items = [{"find_number": "40", "part_number": "ZZ-HW-SPRING", "description": "SPRING", "line_type": "hardware"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    assert "ZZ-HW-SPRING" in _parts_by_number(db_session)


@pytest.mark.api
@pytest.mark.requires_db
def test_stated_customer_supplied_sourcing_flags_a_new_part(client: TestClient, db_session: Session):
    """A sheet's Sourcing column alone (flag untouched) must not create an unflagged part and 422."""
    items = [{"find_number": "5", "description": "PANEL", "sourcing": "customer supplied"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    part = _parts_by_number(db_session)[f"{DRAWING}-5"]
    assert part.customer_supplied is True
    line = db_session.query(BOMItem).one()
    assert (line.sourcing, line.item_type) == ("customer_supplied", "buy")


@pytest.mark.api
@pytest.mark.requires_db
def test_stated_customer_supplied_sourcing_on_an_existing_unflagged_part_keeps_the_422(
    client: TestClient, db_session: Session
):
    existing = _part(db_session, f"{DRAWING}-5")
    items = [{"find_number": "5", "description": "PANEL", "sourcing": "customer_supplied"}]
    before = _counts(db_session)
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert _counts(db_session) == before
    db_session.expire_all()
    assert db_session.get(Part, existing.id).customer_supplied is False


@pytest.mark.api
@pytest.mark.requires_db
def test_unit_setup_assembly_promotion_is_required_audit(client: TestClient, db_session: Session):
    assembly = _part(db_session, UNIT, part_type="manufactured", drawing_number=DRAWING, revision="0")
    items = [{"find_number": "2", "description": "PLATE"}]
    resp = client.post(COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=items))
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    db_session.expire_all()
    assert db_session.get(Part, assembly.id).part_type == "assembly"
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "part", AuditLog.resource_id == assembly.id, AuditLog.action == "UPDATE")
        .one()
    )
    assert row.extra_data["source"] == "unit_setup" and row.extra_data["role"] == "assembly"


@pytest.mark.api
@pytest.mark.requires_db
def test_failed_promotion_audit_rolls_the_unit_setup_back(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    assembly = _part(db_session, UNIT, part_type="manufactured", drawing_number=DRAWING, revision="0")
    real = AuditService.log_required

    def _fail_updates(self, action, resource_type, **kwargs):
        if action == AuditService.ACTIONS["UPDATE"]:
            raise AuditWriteError("down")
        return real(self, action, resource_type, **kwargs)

    monkeypatch.setattr(AuditService, "log_required", _fail_updates)
    before = _counts(db_session)
    resp = client.post(
        COMMIT_URL, headers=_headers(db_session), json=_unit_payload(items=[{"find_number": "2", "description": "P"}])
    )
    assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, resp.text
    assert _counts(db_session) == before
    db_session.expire_all()
    assert db_session.get(Part, assembly.id).part_type == "manufactured"
