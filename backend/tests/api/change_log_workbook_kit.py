"""Synthetic unit change log workbooks and route helpers for the PR 4d matrix tests.

Every value here is fictitious (ZZ-100-TEST-A, initials xyz / abc / qrs). The builder writes the
workbook's own layout -- A1 title, C2 / C3 / A4 header block, the four row-4 group merges, the
row-5 labels with INITIALS four times -- so the reader is exercised against the shape it reads,
and every knob the brief's fixture names (an int 304 in C, a bare SPLICED E heading, a G2 formula,
a hidden sheet, cell comments, formatting past the data) is a parameter.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import PatternFill
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOMItem
from app.models.customer import Customer
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.user import User, UserRole
from app.services.part_change_export_service import HEADERS
from tests.api.kiosk_test_helpers import _next, ensure_company, make_user, user_headers

API = "/api/v1"
PREVIEW = f"{API}/part-change-log/import/preview"
COMMIT = f"{API}/part-change-log/import/commit"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
D1, D2, D3 = datetime(2024, 3, 4), datetime(2024, 3, 6), datetime(2024, 4, 1)
COLUMNS = "ABCDEFGHIJKLMNOPQR"


def row(**cells: Any) -> List[Any]:
    """One A-R row; unspecified columns are empty."""
    values: List[Any] = [None] * 18
    for letter, value in cells.items():
        values[COLUMNS.index(letter)] = value
    return values


@dataclass
class SheetSpec:
    drawing: Optional[str] = "ZZ-100-TEST-A"
    revision: Optional[str] = "Rev. 0"
    rows: Sequence[Sequence[Any]] = field(default_factory=lambda: [row(A=1, D=1, F="PLATE")])
    name: Optional[str] = None
    a4: Optional[str] = None  # default "<drawing>  <revision>"
    title: str = "UNIT CHANGE LOG"
    headers: Sequence[str] = HEADERS
    e_header: Optional[str] = None
    g2: Any = None  # a value, or "=..." for a real formula
    comments: Sequence[Tuple[str, str]] = ()
    state: str = "visible"
    styled_rows_past_data: int = 0
    header_row: int = 5
    extra_cells: Dict[str, Any] = field(default_factory=dict)


def build(*specs: SheetSpec) -> bytes:
    """An .xlsx holding one worksheet per spec, in order."""
    workbook = Workbook()
    for index, spec in enumerate(specs or (SheetSpec(),)):
        worksheet = workbook.active if index == 0 else workbook.create_sheet()
        worksheet.title = spec.name or f"{spec.drawing} {spec.revision}"[:31]
        worksheet["A1"] = spec.title
        worksheet["A2"], worksheet["C2"] = "Unit / Drawing #:", spec.drawing
        worksheet["A3"], worksheet["C3"] = "Current Revision:", spec.revision
        worksheet["F2"], worksheet["F3"] = "Last Updated:", "File Owner:"
        if spec.g2 is not None:
            worksheet["G2"] = spec.g2  # a "=..." string stays a real formula here
        worksheet["A4"] = spec.a4 if spec.a4 is not None else f"{spec.drawing}  {spec.revision}"
        group_row = spec.header_row - 1
        for cell_range, column, label in (
            ("G{r}:I{r}", "G", "ENGINEERING CHANGES"),
            ("J{r}:K{r}", "J", "PRODUCTION VERIFIED ENG. CHANGE"),
            ("L{r}:N{r}", "L", "PRODUCTION FLOOR SUGGESTIONS"),
            ("O{r}:R{r}", "O", "ENGINEERING RESPONSE TO SUGGESTION"),
        ):
            worksheet[f"{column}{group_row}"] = label
            worksheet.merge_cells(cell_range.format(r=group_row))
        headers = list(spec.headers)
        if spec.e_header is not None:
            headers[4] = spec.e_header
        for column, label in enumerate(headers, start=1):
            worksheet.cell(row=spec.header_row, column=column, value=label)
        first = spec.header_row + 1
        for offset, values in enumerate(spec.rows):
            for column, value in enumerate(values, start=1):
                if value is None:
                    continue
                cell = worksheet.cell(row=first + offset, column=column, value=value)
                if isinstance(value, str) and value.startswith("="):
                    cell.data_type = "s"  # text typed into a data cell, not a formula
        fill = PatternFill("solid", fgColor="FCE4D6")
        for offset in range(spec.styled_rows_past_data):
            for column in range(1, 19):
                worksheet.cell(row=first + len(spec.rows) + offset, column=column).fill = fill
        for ref, value in spec.extra_cells.items():
            worksheet[ref] = value
        for ref, text in spec.comments:
            worksheet[ref].comment = Comment(text, "tester")
        worksheet.sheet_state = spec.state
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def fixture_rows() -> List[List[Any]]:
    """The brief's sheet-1 fixture: every group, the item-number shapes, a reminder."""
    return [
        # ENG + VER (xyz changed it, abc verified it).
        row(A=1, B=0.25, C="A36", D=1, F="BASE PLATE 10 x 20", G="Moved hole 1 in.", H=D1, I="xyz", J=D2, K="abc"),
        row(A="2-1", D=1, E="SPLICED", F="RAIL 4 x 96"),
        row(A="2-2", D=1, E="SPLICED", F="RAIL 4 x 96"),
        row(A="3a", D=2, F="GUSSET", G=" "),  # whitespace-only G is blank
        row(A="4-a", D=1, F="TAB"),  # a sub-item with E blank: flagged
        # SUG + RESP "Under Review".
        row(
            A=5,
            B="Hardware",
            D=4,
            F="BOLT 1/2-13",
            L="Use a longer bolt",
            M=D1,
            N="xyz",
            O="Under Review",
            P="Checking stock",
            Q=D2,
            R="abc",
        ),
        row(A=6, D=1, F="COVER", L="log it"),  # a reminder: skipped and listed
    ]


def fixture_workbook() -> bytes:
    """Three sheets: the main fixture (with a cell comment), an int-304 / bare-SPLICED sheet, a G2 formula."""
    return build(
        SheetSpec(rows=fixture_rows(), comments=[("B6", "Thicker plate than the print")]),
        SheetSpec(
            drawing="ZZ-200-TEST-A",
            rows=[
                row(A="1-1", C=304, D=2, E="SPLICED", F="STRAP 2 x 30"),
                row(A="1-2", C=304, D=2, E="SPLICED", F="STRAP 2 x 15"),
            ],
            e_header="SPLICED",
            g2=None,
        ),
        SheetSpec(drawing="ZZ-300-TEST-A", rows=[row(A=1, D=1, F="LUG")], g2="=MAX(H6:H20)"),
    )


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    for key in ("granted_operator", "granted_supervisor"):
        users[key].engineering_authorized = True
        users[key].engineering_authorized_at = datetime.utcnow()
        users[key].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def make_customer(db: Session, company_id: int = 1) -> Customer:
    ensure_company(db, company_id)
    customer = Customer(name=f"Test Customer {_next()}", company_id=company_id)
    db.add(customer)
    db.commit()
    return customer


@pytest.fixture
def customer(db_session: Session) -> Customer:
    return make_customer(db_session)


# --------------------------------------------------------------------------- route helpers


def headers_for(people: Dict[str, User], key: str = "manager") -> dict:
    return user_headers(people[key])


def form(customer_id: int, initials_map: Optional[Dict[str, Any]] = None, **extra: Any) -> Dict[str, str]:
    data = {"customer_id": str(customer_id), "initials_map": json.dumps(initials_map or {})}
    data.update({key: value if isinstance(value, str) else json.dumps(value) for key, value in extra.items()})
    return data


def preview(client, headers, content: bytes, customer_id: int, initials_map=None):
    return client.post(
        PREVIEW,
        headers=headers,
        files={"file": ("change-log.xlsx", content, XLSX)},
        data=form(customer_id, initials_map),
    )


def commit(client, headers, content: bytes, customer_id: int, body: dict, initials_map=None, sheets=None):
    names = sheets or [sheet["sheet_name"] for sheet in body["sheets"]]
    hashes = {sheet["sheet_name"]: sheet["plan_hash"] for sheet in body["sheets"] if sheet["sheet_name"] in names}
    return client.post(
        COMMIT,
        headers=headers,
        files={"file": ("change-log.xlsx", content, XLSX)},
        data=form(
            customer_id,
            initials_map,
            sheet_names=names,
            expected_source_hash=body["source_hash"],
            expected_plan_hashes=hashes,
        ),
    )


def import_ok(client, people, content: bytes, customer_id: int, initials_map=None, sheets=None, key="manager") -> dict:
    """Preview then commit (every sheet unless ``sheets``); asserts both succeed."""
    response = preview(client, headers_for(people, key), content, customer_id, initials_map)
    assert response.status_code == 200, response.text
    body = response.json()
    for sheet in body["sheets"]:
        if sheets is None or sheet["sheet_name"] in sheets:
            assert sheet["errors"] == [], sheet["errors"]
    result = commit(client, headers_for(people, key), content, customer_id, body, initials_map, sheets)
    assert result.status_code == 200, result.text
    return result.json()


def only_sheet(response) -> dict:
    assert response.status_code == 200, response.text
    (sheet,) = response.json()["sheets"]
    return sheet


def state(db: Session) -> Tuple[int, int, int, int, int]:
    """Row counts a write would move: parts, BOM lines, entries, events, audit rows."""
    db.expire_all()
    return (
        db.query(Part).count(),
        db.query(BOMItem).count(),
        db.query(PartChangeEntry).count(),
        db.query(PartChangeEvent).count(),
        db.query(AuditLog).count(),
    )


def unit(db: Session, number: str = "ZZ-100-TEST-A", company_id: int = 1) -> Part:
    db.expire_all()
    return db.query(Part).filter(Part.part_number == number, Part.company_id == company_id).one()


def api_token_headers(client, people, holder: User, **extra: Any) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "bot", **extra}, headers=headers_for(people, "admin")
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


def messages(issues: Sequence[dict]) -> List[str]:
    return [issue["message"] for issue in issues]
