"""BOM-line sourcing / splice group: the paths ``test_bom_sourcing_splice.py`` does not reach.

Unit Change Log PR 1 (migration 139). Covers:

* the pure rule set in ``services/bom_line_sourcing`` (spellings, the splice prefix, the default);
* the database itself: the ``ck_bom_items_sourcing`` CHECK refuses an unknown value and the
  ``server_default`` gives a raw insert ``in_house`` (SQLite enforces CHECK constraints, so this
  executes rather than dialect-compiles);
* the Excel ``/bom/import/preview`` column mapping (with and without the new columns);
* the one-shot LLM ``/bom/import`` path (fields stored; a bad line refused and rolled back);
* the review-commit importer's splice refusal;
* the audit trail: a line create and a sourcing change both land in ``bom_line`` audit rows;
* tenant isolation and RBAC on the line-update door that now carries the new fields.
"""

import io
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem, BOMSourcing
from app.models.part import Part
from app.models.user import UserRole
from app.services.bom_line_sourcing import (
    default_line_sourcing,
    normalize_sourcing,
    normalize_splice_group,
    resolve_line_sourcing,
    splice_prefix,
)
from app.services.import_service import XLSX_MEDIA_TYPE
from tests.api.kiosk_test_helpers import COMPANY_A, COMPANY_B, ensure_company, make_user, user_headers

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _part(db: Session, *, company_id: int = COMPANY_A, customer_supplied: bool = False, part_number=None) -> Part:
    ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=part_number or f"UNIT-{500 + n}-B",
        name=f"Paths part {n}",
        part_type="manufactured",
        unit_of_measure="each",
        is_active=True,
        customer_supplied=customer_supplied,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _bom(db: Session, parent: Part) -> BOM:
    bom = BOM(part_id=parent.id, revision="A", status="draft", is_active=True, company_id=parent.company_id)
    db.add(bom)
    db.commit()
    db.refresh(bom)
    return bom


def _line(db: Session, bom: BOM, component: Part, **fields) -> BOMItem:
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=fields.pop("item_number", 10),
        quantity=1.0,
        item_type=fields.pop("item_type", "buy"),
        line_type="component",
        unit_of_measure="each",
        company_id=bom.company_id,
        **fields,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("in_house", "in_house"),
        ("In-House", "in_house"),
        ("inhouse", "in_house"),
        ("Outsourced", "outsourced"),
        ("Customer Supplied", "customer_supplied"),
        ("customer-furnished", "customer_supplied"),
        (BOMSourcing.OUTSOURCED, "outsourced"),
        (None, None),
        ("   ", None),
    ],
)
def test_normalize_sourcing_spellings(raw, expected):
    assert normalize_sourcing(raw) == expected


@pytest.mark.unit
def test_normalize_sourcing_unknown_is_422_with_line_label():
    with pytest.raises(HTTPException) as exc:
        normalize_sourcing("borrowed", line_label="Line 40")
    assert exc.value.status_code == 422
    assert exc.value.detail.startswith("Line 40: unknown sourcing 'borrowed'")


@pytest.mark.unit
@pytest.mark.parametrize(
    "find_number,expected",
    [("27-1", "27"), (" 27-12 ", "27"), ("27", None), (None, None), ("-3", None), ("A1-B-2", "A1")],
)
def test_splice_prefix(find_number, expected):
    assert splice_prefix(find_number) == expected


@pytest.mark.unit
def test_splice_group_normalization_and_length_cap():
    assert normalize_splice_group("  27 ") == "27"
    assert normalize_splice_group("") is None
    assert normalize_splice_group(None) is None
    with pytest.raises(HTTPException) as exc:
        normalize_splice_group("X" * 21)
    assert exc.value.status_code == 422


@pytest.mark.unit
def test_default_sourcing_mirrors_customer_supplied_flag_and_stated_value_wins():
    flagged = SimpleNamespace(customer_supplied=True)
    plain = SimpleNamespace(customer_supplied=False)
    assert default_line_sourcing(flagged) == "customer_supplied"
    assert default_line_sourcing(plain) == "in_house"
    assert default_line_sourcing(None) == "in_house"
    # A stated value is returned as stated (validated elsewhere), never rewritten to the default.
    assert resolve_line_sourcing("outsourced", flagged) == "outsourced"


# ---------------------------------------------------------------------------
# Database: CHECK + server default
# ---------------------------------------------------------------------------


@pytest.mark.requires_db
def test_check_constraint_refuses_unknown_sourcing(db_session: Session):
    bom = _bom(db_session, _part(db_session))
    component = _part(db_session)
    db_session.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=component.id,
            item_number=10,
            quantity=1.0,
            item_type="buy",
            line_type="component",
            unit_of_measure="each",
            company_id=COMPANY_A,
            sourcing="borrowed",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


@pytest.mark.requires_db
@pytest.mark.parametrize("value", [member.value for member in BOMSourcing])
def test_check_constraint_accepts_every_enum_value(db_session: Session, value: str):
    bom = _bom(db_session, _part(db_session))
    item = _line(db_session, bom, _part(db_session), sourcing=value)
    assert item.sourcing == value


@pytest.mark.requires_db
def test_server_default_gives_a_raw_insert_in_house(db_session: Session):
    """A writer that never names the column (pre-139 code, raw SQL) gets ``in_house``."""
    bom = _bom(db_session, _part(db_session))
    component = _part(db_session)
    db_session.execute(
        text(
            "INSERT INTO bom_items (bom_id, component_part_id, item_number, quantity, item_type, line_type, "
            "unit_of_measure, company_id, scrap_factor, lead_time_offset, is_optional, is_alternate) "
            "VALUES (:bom, :comp, 10, 1.0, 'BUY', 'COMPONENT', 'each', :co, 0, 0, 0, 0)"
        ),
        {"bom": bom.id, "comp": component.id, "co": COMPANY_A},
    )
    db_session.commit()
    row = db_session.execute(
        text("SELECT sourcing, splice_group FROM bom_items WHERE bom_id = :bom"), {"bom": bom.id}
    ).one()
    assert tuple(row) == ("in_house", None)


# ---------------------------------------------------------------------------
# Excel preview mapping
# ---------------------------------------------------------------------------


def _xlsx(rows) -> bytes:
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


def _preview(client: TestClient, headers: dict, rows):
    return client.post(
        "/api/v1/bom/import/preview",
        headers=headers,
        files={"file": ("bom.xlsx", io.BytesIO(_xlsx(rows)), XLSX_MEDIA_TYPE)},
    )


@pytest.mark.api
@pytest.mark.requires_db
def test_excel_preview_maps_the_new_optional_columns(client: TestClient, db_session: Session):
    headers = user_headers(make_user(db_session, role=UserRole.MANAGER))
    resp = _preview(
        client,
        headers,
        [
            ["Item", "Part Number", "Description", "Qty", "Find #", "Sourcing", "Splice Group"],
            [10, "ACME-PC-10", "Splice piece", 1, "27-1", "Outsourced", "27"],
            [20, "ACME-PC-20", "Bracket", 2, "", "", ""],
        ],
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    mapping = body["suggested_mapping"]
    assert (mapping["find_number"], mapping["sourcing"], mapping["splice_group"]) == (4, 5, 6)
    first, second = body["items"]
    # Preview passes the cells through as written; normalization happens on commit.
    assert (first["find_number"], first["sourcing"], first["splice_group"]) == ("27-1", "Outsourced", "27")
    assert (second["find_number"], second["sourcing"], second["splice_group"]) == (None, None, None)


@pytest.mark.api
@pytest.mark.requires_db
def test_excel_preview_without_new_columns_leaves_them_unmapped(client: TestClient, db_session: Session):
    headers = user_headers(make_user(db_session, role=UserRole.MANAGER))
    resp = _preview(client, headers, [["Part Number", "Description", "Qty"], ["ACME-PC-30", "Plate", 1]])
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert body["suggested_mapping"]["sourcing"] is None
    assert body["suggested_mapping"]["splice_group"] is None
    item = body["items"][0]
    assert (item["sourcing"], item["splice_group"]) == (None, None)


# ---------------------------------------------------------------------------
# Review-commit importer: splice refusal
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_commit_import_refuses_a_splice_group_that_does_not_match_its_find_number(
    client: TestClient, db_session: Session
):
    headers = user_headers(make_user(db_session, role=UserRole.MANAGER))
    resp = client.post(
        "/api/v1/bom/import/commit",
        headers=headers,
        json={
            "document_type": "bom",
            "assembly": {"part_number": "ACME-ASSY-SPL", "name": "Assy"},
            "items": [
                {
                    "line_number": 30,
                    "part_number": "ACME-SPL-1",
                    "description": "Piece",
                    "item_type": "buy",
                    "find_number": "27-1",
                    "splice_group": "28",
                }
            ],
        },
    )
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "Line 30" in resp.json()["detail"]
    db_session.expire_all()
    assert db_session.query(Part).filter(Part.part_number.in_(["ACME-ASSY-SPL", "ACME-SPL-1"])).count() == 0


# ---------------------------------------------------------------------------
# One-shot LLM importer (POST /bom/import)
# ---------------------------------------------------------------------------


def _stub_llm(monkeypatch: pytest.MonkeyPatch, assembly_number: str, items: list) -> None:
    monkeypatch.setattr("app.api.endpoints.bom.save_uploaded_document", lambda content, filename: "/tmp/fake.pdf")
    monkeypatch.setattr(
        "app.api.endpoints.bom.extract_text_from_document",
        lambda path: SimpleNamespace(text="BOM document text " * 10, is_ocr=False),
    )
    monkeypatch.setattr(
        "app.api.endpoints.bom.extract_bom_data_with_llm",
        lambda text, is_ocr=False, company_id=None: {
            "document_type": "bom",
            "assembly": {"part_number": assembly_number, "name": "LLM Assembly", "revision": "A"},
            "items": items,
            "extraction_confidence": "high",
        },
    )


def _llm_import(client: TestClient, headers: dict):
    return client.post(
        "/api/v1/bom/import",
        headers=headers,
        files={"file": ("bom.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
    )


@pytest.mark.api
@pytest.mark.requires_db
def test_llm_import_stores_sourcing_and_splice_group(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    headers = user_headers(make_user(db_session, role=UserRole.MANAGER))
    _part(db_session, customer_supplied=True, part_number="ACME-LLM-CS")
    _stub_llm(
        monkeypatch,
        "ACME-LLM-ASSY",
        [
            {
                "line_number": 10,
                "part_number": "ACME-LLM-PC",
                "description": "Splice piece",
                "quantity": 1,
                "item_type": "buy",
                "find_number": "27-2",
                "splice_group": "27",
                "sourcing": "outsourced",
            },
            # No sourcing stated: defaults from the customer-supplied component.
            {"line_number": 20, "part_number": "ACME-LLM-CS", "description": "Kit", "quantity": 1, "item_type": "buy"},
        ],
    )
    resp = _llm_import(client, headers)
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    lines = db_session.query(BOMItem).filter(BOMItem.bom_id == resp.json()["bom_id"]).order_by(BOMItem.item_number)
    assert [(line.sourcing, line.splice_group) for line in lines] == [
        ("outsourced", "27"),
        ("customer_supplied", None),
    ]


@pytest.mark.api
@pytest.mark.requires_db
def test_llm_import_refuses_an_inconsistent_line_and_rolls_back(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    headers = user_headers(make_user(db_session, role=UserRole.MANAGER))
    _part(db_session, customer_supplied=True, part_number="ACME-LLM-CS2")
    _stub_llm(
        monkeypatch,
        "ACME-LLM-ASSY2",
        [
            {"line_number": 10, "part_number": "ACME-LLM-NEW", "description": "New", "quantity": 1},
            {
                "line_number": 20,
                "part_number": "ACME-LLM-CS2",
                "description": "Kit",
                "quantity": 1,
                "item_type": "buy",
                "sourcing": "in_house",
            },
        ],
    )
    resp = _llm_import(client, headers)
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "ACME-LLM-CS2" in resp.json()["detail"]
    db_session.expire_all()
    assert db_session.query(Part).filter(Part.part_number.in_(["ACME-LLM-ASSY2", "ACME-LLM-NEW"])).count() == 0
    assert db_session.query(AuditLog).filter(AuditLog.resource_identifier == "ACME-LLM-ASSY2 BOM rev A").count() == 0


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_line_create_and_sourcing_change_are_audited(client: TestClient, db_session: Session):
    user = make_user(db_session, role=UserRole.MANAGER)
    headers = user_headers(user)
    bom = _bom(db_session, _part(db_session))
    component = _part(db_session)

    created = client.post(
        f"/api/v1/bom/{bom.id}/items",
        headers=headers,
        json={"component_part_id": component.id, "item_number": 10, "item_type": "buy", "find_number": "27-1"},
    )
    assert created.status_code == status.HTTP_200_OK, created.text
    item_id = created.json()["id"]

    create_row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "bom_line", AuditLog.resource_id == item_id, AuditLog.action == "CREATE")
        .one()
    )
    assert create_row.new_values["sourcing"] == "in_house"
    assert create_row.company_id == COMPANY_A

    changed = client.put(
        f"/api/v1/bom/items/{item_id}", headers=headers, json={"sourcing": "outsourced", "splice_group": "27"}
    )
    assert changed.status_code == status.HTTP_200_OK, changed.text

    update_row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "bom_line", AuditLog.resource_id == item_id, AuditLog.action == "UPDATE")
        .one()
    )
    assert update_row.old_values["sourcing"] == "in_house"
    assert update_row.new_values["sourcing"] == "outsourced"
    assert update_row.new_values["splice_group"] == "27"
    assert update_row.user_id == user.id


@pytest.mark.api
@pytest.mark.requires_db
def test_refused_sourcing_change_writes_nothing(client: TestClient, db_session: Session):
    headers = user_headers(make_user(db_session, role=UserRole.MANAGER))
    bom = _bom(db_session, _part(db_session))
    item = _line(db_session, bom, _part(db_session, part_number="ACME-PLAIN-AUD"))

    refused = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"sourcing": "customer_supplied"})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, refused.text
    db_session.expire_all()
    assert db_session.get(BOMItem, item.id).sourcing == "in_house"
    assert (
        db_session.query(AuditLog).filter(AuditLog.resource_type == "bom_line", AuditLog.resource_id == item.id).count()
        == 0
    )


# ---------------------------------------------------------------------------
# Tenancy + RBAC on the line-update door
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_another_companys_line_is_404_and_untouched(client: TestClient, db_session: Session):
    foreign_bom = _bom(db_session, _part(db_session, company_id=COMPANY_B))
    foreign_item = _line(db_session, foreign_bom, _part(db_session, company_id=COMPANY_B))
    headers = user_headers(make_user(db_session, company_id=COMPANY_A, role=UserRole.ADMIN))

    resp = client.put(
        f"/api/v1/bom/items/{foreign_item.id}", headers=headers, json={"sourcing": "outsourced", "splice_group": None}
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND, resp.text
    db_session.expire_all()
    assert db_session.get(BOMItem, foreign_item.id).sourcing == "in_house"

    foreign_get = client.get(f"/api/v1/bom/{foreign_bom.id}/flatten", headers=headers)
    assert foreign_get.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.api
@pytest.mark.requires_db
@pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER])
def test_floor_roles_cannot_set_sourcing(client: TestClient, db_session: Session, role: UserRole):
    bom = _bom(db_session, _part(db_session))
    item = _line(db_session, bom, _part(db_session))
    headers = user_headers(make_user(db_session, role=role))

    put = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"sourcing": "outsourced"})
    assert put.status_code == status.HTTP_403_FORBIDDEN, put.text
    post = client.post(
        f"/api/v1/bom/{bom.id}/items",
        headers=headers,
        json={"component_part_id": _part(db_session).id, "item_number": 20, "item_type": "buy"},
    )
    assert post.status_code == status.HTTP_403_FORBIDDEN, post.text
    db_session.expire_all()
    assert db_session.get(BOMItem, item.id).sourcing == "in_house"
