"""The unit change log workbook import and the sheet export (PR 4d).

Drives the real routes over synthetic workbooks built here with openpyxl -- every value is
fictitious (ZZ-100-TEST-A, CNC 99001, initials xyz / abc):

* **Reader** -- positional A-R read, label checks, continuation rows, "log it" reminders, flags
  (identical splice sizes, sub-item not SPLICED, cell comments, blank status), hidden sheets,
  half-filled groups, future dates, archive caps (zip bomb, not a zip, oversize).
* **Preview / commit** -- the preview writes nothing; the commit creates the unit, its BOM lines
  and one entry per change / suggestion with its events and required audit rows; a re-run writes
  nothing at all; a renamed revision does not re-import; an entry typed in the app is skipped;
  hash and selection mismatches are 409 / 422; a failed audit is 503 with nothing saved.
* **Gates** -- Admin / Manager only, API tokens 403, foreign customer / user refused, MCP absence.
* **Export** -- layout, continuation rows, hardening, the gate matrix, and the round trip: a
  preview of an export has nothing to write.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.security import create_access_token
from app.core.time_utils import resolve_zone
from app.main import app
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_CHANGE_IMPORT_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.customer import Customer
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.user import User, UserRole
from app.services import part_change_import_service as importer
from app.services.audit_service import AuditService, AuditWriteError
from app.services.import_service import MAX_IMPORT_FILE_BYTES, ImportFileError
from app.services.part_change_export_service import HEADERS
from app.services.part_change_service import BADGE_ONLY_DETAIL
from tests.api.kiosk_test_helpers import _next, bearer, ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
PREVIEW = f"{API}/part-change-log/import/preview"
COMMIT = f"{API}/part-change-log/import/commit"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
D1, D2, D3 = datetime(2024, 3, 4), datetime(2024, 3, 6), datetime(2024, 4, 1)


# --------------------------------------------------------------------------- workbook builder


def _row(**cells: Any) -> List[Any]:
    values: List[Any] = [None] * 18
    for letter, value in cells.items():
        values["ABCDEFGHIJKLMNOPQR".index(letter)] = value
    return values


def default_rows() -> List[List[Any]]:
    return [
        _row(A=1, D=1, F="BASE PLATE 10 x 20", G="Moved hole 1 in.", H=D1, I="xyz", J=D2, K="abc"),
        _row(A="7-1", D=2, E="SPLICED", F="RAIL 4 x 96"),
        _row(A="7-2", D=2, E="SPLICED", F="RAIL 4 x 96"),
        _row(
            A=9,
            B="Hardware",
            D=4,
            F="BOLT 1/2-13",
            L="Use a longer bolt",
            M=D1,
            N="xyz",
            O="Approved",
            P="Agreed, next run",
            Q=D2,
            R="abc",
        ),
        _row(A=9, G="Changed bolt grade", H=D3, I="xyz"),
        _row(A="UNIT", L="log it", G=None),
    ]


def build_workbook(
    drawing: str = "ZZ-100-TEST-A",
    revision: str = "Rev. 0",
    rows: Optional[Sequence[Sequence[Any]]] = None,
    *,
    title: str = "UNIT CHANGE LOG",
    headers: Sequence[str] = HEADERS,
    sheet_name: Optional[str] = None,
    hidden_sheet: bool = False,
    comment_cell: Optional[str] = None,
    extra_sheets: Sequence[Sequence[Any]] = (),
) -> bytes:
    workbook = Workbook()
    sheets = [(workbook.active, drawing, revision, rows, sheet_name)]
    for spec in extra_sheets:
        sheets.append((workbook.create_sheet(), *spec))
    for worksheet, sheet_drawing, sheet_revision, sheet_rows, name in sheets:
        worksheet.title = name or f"{sheet_drawing} {sheet_revision}"[:31]
        worksheet["A1"] = title
        worksheet["A2"], worksheet["C2"] = "Unit / Drawing #:", sheet_drawing
        worksheet["A3"], worksheet["C3"] = "Current Revision:", sheet_revision
        worksheet["A4"] = f"{sheet_drawing}  {sheet_revision}"
        worksheet["G4"], worksheet["J4"] = "ENGINEERING CHANGES", "PRODUCTION VERIFIED ENG. CHANGE"
        worksheet["L4"], worksheet["O4"] = "PRODUCTION FLOOR SUGGESTIONS", "ENGINEERING RESPONSE TO SUGGESTION"
        for column, label in enumerate(headers, start=1):
            worksheet.cell(row=5, column=column, value=label)
        for offset, values in enumerate(default_rows() if sheet_rows is None else sheet_rows):
            for column, value in enumerate(values, start=1):
                if value is not None:
                    cell = worksheet.cell(row=6 + offset, column=column, value=value)
                    if isinstance(value, str) and value.startswith("="):
                        cell.data_type = "s"  # text typed into the sheet, not a formula
    if comment_cell:
        workbook.active[comment_cell].comment = Comment("Ask the lead about this", "tester")
    if hidden_sheet:
        hidden = workbook.create_sheet("Old copy")
        hidden["A1"] = "UNIT CHANGE LOG"
        hidden.sheet_state = "hidden"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# --------------------------------------------------------------------------- fixtures / helpers


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    users["granted_operator"].engineering_authorized = True
    users["granted_operator"].engineering_authorized_at = datetime.utcnow()
    users["granted_operator"].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


@pytest.fixture
def customer(db_session: Session) -> Customer:
    ensure_company(db_session, 1)
    row = Customer(name=f"Test Customer {_next()}", company_id=1)
    db_session.add(row)
    db_session.commit()
    return row


def _h(people: Dict[str, User], key: str = "manager") -> dict:
    return user_headers(people[key])


def _form(customer_id: int, initials_map: Optional[Dict[str, Any]] = None, **extra: Any) -> Dict[str, str]:
    form = {"customer_id": str(customer_id), "initials_map": json.dumps(initials_map or {})}
    form.update({key: value if isinstance(value, str) else json.dumps(value) for key, value in extra.items()})
    return form


def _preview(client, headers, content: bytes, customer_id: int, initials_map=None):
    return client.post(
        PREVIEW,
        headers=headers,
        files={"file": ("change-log.xlsx", content, XLSX)},
        data=_form(customer_id, initials_map),
    )


def _commit(client, headers, content: bytes, customer_id: int, preview: dict, initials_map=None, sheets=None):
    names = sheets or [sheet["sheet_name"] for sheet in preview["sheets"]]
    hashes = {sheet["sheet_name"]: sheet["plan_hash"] for sheet in preview["sheets"] if sheet["sheet_name"] in names}
    return client.post(
        COMMIT,
        headers=headers,
        files={"file": ("change-log.xlsx", content, XLSX)},
        data=_form(
            customer_id,
            initials_map,
            sheet_names=names,
            expected_source_hash=preview["source_hash"],
            expected_plan_hashes=hashes,
        ),
    )


def _import(client, people, content: bytes, customer_id: int, initials_map=None) -> dict:
    preview = _preview(client, _h(people), content, customer_id, initials_map)
    assert preview.status_code == 200, preview.text
    for sheet in preview.json()["sheets"]:
        assert sheet["errors"] == [], sheet["errors"]
    response = _commit(client, _h(people), content, customer_id, preview.json(), initials_map)
    assert response.status_code == 200, response.text
    return response.json()


def _state(db: Session):
    db.expire_all()
    return (
        db.query(Part).count(),
        db.query(BOMItem).count(),
        db.query(PartChangeEntry).count(),
        db.query(PartChangeEvent).count(),
        db.query(AuditLog).count(),
    )


def _api_token_headers(client, people, holder: User, **extra: Any) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "bot", **extra}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


# --------------------------------------------------------------------------- reader (pure)


class TestReader:
    def test_reads_lines_groups_continuations_and_reminders(self):
        read = importer.read_workbook(build_workbook(), today=date(2026, 12, 10))
        (sheet,) = read.sheets
        assert sheet.errors == []
        assert (sheet.drawing, sheet.revision) == ("ZZ-100-TEST-A", "0")
        finds = [(row.find, row.is_line) for row in sheet.rows]
        assert finds == [("1", True), ("7-1", True), ("7-2", True), ("9", True), ("9", False), (None, False)]
        first = sheet.rows[0]
        assert first.eng is not None and first.eng.verified_initials == "abc" and first.eng.on == D1.date()
        bolt = sheet.rows[3]
        assert bolt.hardware and bolt.sug is not None and bolt.sug.status == "approved"
        assert bolt.sug.response_text == "Agreed, next run"
        assert [reminder.text for reminder in sheet.reminders] == ["log it"]
        kinds = {flag.kind for flag in sheet.flags}
        assert "splice_same_size" in kinds

    def test_a_sub_item_not_spliced_and_a_blank_status_are_flagged(self):
        rows = [_row(A="12-3", D=1, F="TAB"), _row(A=13, D=1, F="CLIP", L="Round it", M=D1, N="xyz")]
        (sheet,) = importer.read_workbook(build_workbook(rows=rows), today=date(2026, 12, 10)).sheets
        kinds = [flag.kind for flag in sheet.flags]
        assert "sub_item_not_spliced" in kinds and "blank_status" in kinds
        assert sheet.rows[1].sug is not None and sheet.rows[1].sug.status == "open"

    def test_a_cell_comment_is_flagged_never_imported(self):
        content = build_workbook(comment_cell="G6")
        (sheet,) = importer.read_workbook(content, today=date(2026, 12, 10)).sheets
        comments = [flag for flag in sheet.flags if flag.kind == "cell_comment"]
        assert len(comments) == 1 and comments[0].cell == "G6" and "Ask the lead" in comments[0].message

    def test_hidden_sheets_are_skipped(self):
        read = importer.read_workbook(build_workbook(hidden_sheet=True), today=date(2026, 12, 10))
        assert read.skipped_sheets == ["Old copy"] and len(read.sheets) == 1

    def test_wrong_title_or_headings_refuse_the_sheet(self):
        (sheet,) = importer.read_workbook(build_workbook(title="Inventory"), today=date(2026, 12, 10)).sheets
        assert sheet.errors and "UNIT CHANGE LOG" in sheet.errors[0].message
        shifted = list(HEADERS)
        shifted[8] = "NOTES"
        (sheet,) = importer.read_workbook(build_workbook(headers=shifted), today=date(2026, 12, 10)).sheets
        assert sheet.errors and "I should read INITIALS" in sheet.errors[0].message

    @pytest.mark.parametrize(
        "row, fragment",
        [
            (_row(A=1, D=1, F="X", G="Changed", I="xyz"), "H is blank"),
            (_row(A=1, D=1, F="X", H=D1, I="xyz"), "the text) is blank"),
            (_row(A=1, D=1, F="X", J=D1, K="abc"), "G (the change) is blank"),
            (_row(A=1, D=1, F="X", O="Approved"), "L (the suggestion) is blank"),
            (_row(A=1, D=1, F="X", L="Do it", M=D1, N="x", O="Maybe"), "is not Open"),
            (_row(A=1, D=0, F="X"), "quantity per unit"),
            (_row(A=1, D=1, E="BENT", F="X"), "is not SPLICED"),
            (_row(A="1.2.3", D=1, F="X"), "is not an item number"),
        ],
    )
    def test_half_filled_and_bad_rows_are_errors(self, row, fragment):
        (sheet,) = importer.read_workbook(build_workbook(rows=[row]), today=date(2026, 12, 10)).sheets
        assert any(fragment in issue.message for issue in sheet.errors), [i.message for i in sheet.errors]

    def test_a_repeated_item_row_with_details_is_an_error(self):
        rows = [_row(A=1, D=1, F="X"), _row(A=1, D=1, F="Y")]
        (sheet,) = importer.read_workbook(build_workbook(rows=rows), today=date(2026, 12, 10)).sheets
        assert any("continuation row" in issue.message for issue in sheet.errors)

    def test_a_future_date_is_held_on_the_group(self):
        rows = [_row(A=1, D=1, F="X", G="Later", H=datetime(2030, 1, 1), I="xyz")]
        (sheet,) = importer.read_workbook(build_workbook(rows=rows), today=date(2026, 12, 10)).sheets
        assert sheet.errors == []
        assert sheet.rows[0].eng is not None and "future" in sheet.rows[0].eng.errors[0].message

    def test_text_dates_and_serials_are_read(self):
        rows = [
            _row(A=1, D=1, F="X", G="a", H="3/4/24", I="xyz"),
            _row(A=2, D=1, F="Y", G="b", H=45355, I="xyz"),
        ]
        (sheet,) = importer.read_workbook(build_workbook(rows=rows), today=date(2026, 12, 10)).sheets
        assert sheet.rows[0].eng is not None and sheet.rows[0].eng.on == date(2024, 3, 4)
        assert sheet.rows[1].eng is not None and sheet.rows[1].eng.on == date(2024, 3, 4)


class TestArchiveCaps:
    def test_not_a_zip(self):
        with pytest.raises(ImportFileError):
            importer.check_xlsx_archive(b"not a workbook at all")

    def test_a_zip_bomb_is_refused_before_openpyxl(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("xl/workbook.xml", "<workbook/>")
            archive.writestr("xl/worksheets/sheet1.xml", b"0" * (8 * 1024 * 1024))
        with pytest.raises(ImportFileError, match="compressed"):
            importer.check_xlsx_archive(buffer.getvalue())

    def test_a_small_highly_compressible_part_is_not_a_bomb(self):
        # Under the 1 MB floor the ratio is not judged: blank formatted ranges compress past 100:1.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("xl/workbook.xml", "<workbook/>")
            archive.writestr("xl/styles.xml", b"0" * (512 * 1024))
        importer.check_xlsx_archive(buffer.getvalue())

    def test_too_many_parts(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for index in range(importer.MAX_ZIP_ENTRIES + 1):
                archive.writestr(f"x/{index}.xml", "<a/>")
        with pytest.raises(ImportFileError, match="parts"):
            importer.check_xlsx_archive(buffer.getvalue())

    def test_route_answers_400(self, client, people, customer):
        response = _preview(client, _h(people), b"PK-not-really", customer.id)
        assert response.status_code == 400

    def test_an_oversized_commit_is_400_not_a_hash_409(self, client, db_session, people, customer):
        # The router reads one byte past the cap; the size check must answer before the hash compare.
        content = build_workbook()
        preview = _preview(client, _h(people), content, customer.id).json()
        before = _state(db_session)
        oversized = content + b"\0" * (MAX_IMPORT_FILE_BYTES + 1 - len(content))
        response = _commit(client, _h(people), oversized, customer.id, preview)
        assert response.status_code == 400 and "larger than" in response.json()["detail"]
        assert _state(db_session) == before


# --------------------------------------------------------------------------- preview / commit


class TestPreviewAndCommit:
    def test_preview_writes_nothing(self, client, db_session, people, customer):
        before = _state(db_session)
        response = _preview(client, _h(people), build_workbook(), customer.id, {"xyz": people["manager"].id})
        assert response.status_code == 200, response.text
        (sheet,) = response.json()["sheets"]
        assert sheet["status"] == "ok" and sheet["plan_hash"]
        assert sheet["counts"]["entries_new"] == 3 and sheet["counts"]["lines_to_add"] == 4
        assert [row["initials"] for row in sheet["mapped_initials"]] == ["xyz"]
        assert [row["initials"] for row in sheet["unmapped_initials"]] == ["abc"]
        assert _state(db_session) == before

    def test_commit_creates_unit_lines_entries_events_and_audit(self, client, db_session, people, customer):
        body = _import(client, people, build_workbook(), customer.id, {"xyz": people["manager"].id})
        assert body["committed"] and body["written"]["entries"] == 3 and body["written"]["bom_lines"] == 4
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        assert unit.customer_id == customer.id and unit.revision == "0"
        entries = db_session.query(PartChangeEntry).filter(PartChangeEntry.part_id == unit.id).all()
        assert {entry.source for entry in entries} == {"import"}
        assert all(entry.import_source_ref.startswith("ucl1|ZZ-100-TEST-A|") for entry in entries)
        verified = next(entry for entry in entries if entry.description == "Moved hole 1 in.")
        assert verified.status == "verified" and verified.author_id == people["manager"].id
        assert verified.legacy_initials == "xyz" and verified.occurred_on == D1.date()
        suggestion = next(entry for entry in entries if entry.kind == "floor_suggestion")
        assert suggestion.status == "approved" and suggestion.response_text == "Agreed, next run"
        events = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == verified.id).all()
        assert sorted(event.kind for event in events) == ["imported", "verified"]
        verify_event = next(event for event in events if event.kind == "verified")
        assert verify_event.legacy_initials == "abc" and verify_event.actor_id is None
        audit_actions = [
            row.action
            for row in db_session.query(AuditLog).filter(AuditLog.resource_type == "part_change_log_import").all()
        ]
        assert audit_actions == ["IMPORT"]
        assert (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part_change_entry", AuditLog.action == "CREATE")
            .count()
            == 3
        )

    def test_a_re_run_writes_nothing_not_even_an_audit_row(self, client, db_session, people, customer):
        content = build_workbook()
        _import(client, people, content, customer.id)
        db_session.query(BOM).update({"status": "released"})
        db_session.commit()
        before = _state(db_session)
        body = _import(client, people, content, customer.id)
        assert body["written"] == {"parts": 0, "bom_lines": 0, "entries": 0, "events": 0}
        (sheet,) = body["sheets"]
        assert {entry["outcome"] for entry in sheet["entries"]} == {"already_imported"}
        assert _state(db_session) == before

    def test_a_renamed_sheet_does_not_re_import(self, client, db_session, people, customer):
        _import(client, people, build_workbook(), customer.id)
        before = _state(db_session)
        body = _import(client, people, build_workbook(sheet_name="Renamed copy"), customer.id)
        assert body["written"]["entries"] == 0 and _state(db_session) == before

    def test_an_entry_typed_in_the_app_is_already_recorded(self, client, db_session, people, customer):
        rows = [_row(A=1, D=1, F="PLATE", G="Moved hole", H=D1, I="xyz")]
        _import(client, people, build_workbook(rows=[_row(A=1, D=1, F="PLATE")]), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        typed = client.post(
            f"{API}/part-change-log",
            headers=_h(people, "admin"),
            json={
                "part_id": unit.id,
                "kind": "engineering_change",
                "description": "Moved hole",
                "occurred_on": "2024-03-04",
                "find_number": "1",
            },
        )
        assert typed.status_code in (200, 201), typed.text
        preview = _preview(client, _h(people), build_workbook(rows=rows), customer.id)
        (sheet,) = preview.json()["sheets"]
        assert [entry["outcome"] for entry in sheet["entries"]] == ["already_recorded"]

    def test_a_withdrawn_app_entry_does_not_suppress_the_sheet_row(self, client, db_session, people, customer):
        rows = [_row(A=1, D=1, F="PLATE", G="Moved hole", H=D1, I="xyz")]
        _import(client, people, build_workbook(rows=[_row(A=1, D=1, F="PLATE")]), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        typed = client.post(
            f"{API}/part-change-log",
            headers=_h(people, "admin"),
            json={
                "part_id": unit.id,
                "kind": "engineering_change",
                "description": "Moved hole",
                "occurred_on": "2024-03-04",
                "find_number": "1",
            },
        )
        assert typed.status_code in (200, 201), typed.text
        withdrawn = client.post(
            f"{API}/part-change-log/{typed.json()['id']}/withdraw",
            headers=_h(people, "admin"),
            json={"expected_version": typed.json()["version"], "reason": "Entered by mistake"},
        )
        assert withdrawn.status_code == 200, withdrawn.text
        preview = _preview(client, _h(people), build_workbook(rows=rows), customer.id)
        (sheet,) = preview.json()["sheets"]
        assert [entry["outcome"] for entry in sheet["entries"]] == ["new"]
        body = _import(client, people, build_workbook(rows=rows), customer.id)
        assert body["written"]["entries"] == 1

    def test_an_imported_verification_reads_as_the_sheet_day_in_central(self, client, db_session, people, customer):
        _import(client, people, build_workbook(), customer.id)
        entry = db_session.query(PartChangeEntry).filter(PartChangeEntry.description == "Moved hole 1 in.").one()
        assert entry.verified_at is not None
        verified_local = entry.verified_at.replace(tzinfo=timezone.utc).astimezone(resolve_zone("America/Chicago"))
        assert verified_local.date() == D2.date()

    def test_a_revision_mismatch_is_a_sheet_error(self, client, db_session, people, customer):
        _import(client, people, build_workbook(), customer.id)
        preview = _preview(client, _h(people), build_workbook(revision="Rev. 1"), customer.id)
        (sheet,) = preview.json()["sheets"]
        assert sheet["status"] == "error" and "never changes a revision" in sheet["errors"][0]["message"]

    def test_hash_mismatches_are_409_and_write_nothing(self, client, db_session, people, customer):
        content = build_workbook()
        preview = _preview(client, _h(people), content, customer.id).json()
        before = _state(db_session)
        wrong_file = dict(preview, source_hash="0" * 64)
        assert _commit(client, _h(people), content, customer.id, wrong_file).status_code == 409
        changed_map = _commit(client, _h(people), content, customer.id, preview, {"xyz": people["admin"].id})
        assert changed_map.status_code == 409 and "changed after the preview" in changed_map.json()["detail"]
        assert _state(db_session) == before

    def test_an_unknown_sheet_is_422(self, client, people, customer):
        content = build_workbook()
        preview = _preview(client, _h(people), content, customer.id).json()
        response = client.post(
            COMMIT,
            headers=_h(people),
            files={"file": ("x.xlsx", content, XLSX)},
            data=_form(
                customer.id,
                sheet_names=["Nope"],
                expected_source_hash=preview["source_hash"],
                expected_plan_hashes={"Nope": "x"},
            ),
        )
        assert response.status_code == 422

    def test_two_sheets_are_all_or_nothing(self, client, db_session, people, customer):
        bad_rows = [_row(A=1, D=1, F="X", G="Half", I="xyz")]
        content = build_workbook(extra_sheets=[("ZZ-200-TEST-A", "Rev. 0", bad_rows, None)])
        preview = _preview(client, _h(people), content, customer.id).json()
        assert [sheet["status"] for sheet in preview["sheets"]] == ["ok", "error"]
        before = _state(db_session)
        names = [sheet["sheet_name"] for sheet in preview["sheets"]]
        hashes = {name: "0" * 64 for name in names}
        response = client.post(
            COMMIT,
            headers=_h(people),
            files={"file": ("x.xlsx", content, XLSX)},
            data=_form(
                customer.id, sheet_names=names, expected_source_hash=preview["source_hash"], expected_plan_hashes=hashes
            ),
        )
        assert response.status_code == 409 and response.json()["detail"]["errors"]
        assert _state(db_session) == before

    def test_a_failed_audit_is_503_and_saves_nothing(self, client, db_session, people, customer, monkeypatch):
        content = build_workbook()
        preview = _preview(client, _h(people), content, customer.id).json()
        before = _state(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _commit(client, _h(people), content, customer.id, preview)
        assert response.status_code == 503
        assert _state(db_session) == before


# --------------------------------------------------------------------------- gates and tenancy


class TestGates:
    @pytest.mark.parametrize("role", ["quality", "supervisor", "operator", "granted_operator"])
    def test_only_admin_and_manager_import(self, client, people, customer, role):
        assert _preview(client, _h(people, role), build_workbook(), customer.id).status_code == 403

    def test_a_badge_only_session_is_refused_at_preview(self, client, db_session, people, customer):
        admin = people["admin"]
        headers = bearer(create_access_token(subject=admin.id, company_id=admin.company_id, auth_methods=["badge"]))
        before = _state(db_session)
        response = _preview(client, headers, build_workbook(), customer.id)
        assert response.status_code == 403 and response.json()["detail"] == BADGE_ONLY_DETAIL
        assert _state(db_session) == before

    def test_admin_may_preview(self, client, people, customer):
        assert _preview(client, _h(people, "admin"), build_workbook(), customer.id).status_code == 200

    def test_an_api_token_is_refused_on_both_routes(self, client, db_session, people, customer):
        headers = _api_token_headers(client, people, make_user(db_session, role=UserRole.ADMIN))
        content = build_workbook()
        response = _preview(client, headers, content, customer.id)
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_PART_CHANGE
        preview = _preview(client, _h(people), content, customer.id).json()
        before = _state(db_session)
        response = _commit(client, headers, content, customer.id, preview)
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _state(db_session) == before

    def test_a_foreign_customer_is_404_and_a_foreign_user_422(self, client, db_session, people, customer):
        ensure_company(db_session, 2)
        foreign = Customer(name="Other Co Test", company_id=2)
        db_session.add(foreign)
        db_session.commit()
        assert _preview(client, _h(people), build_workbook(), foreign.id).status_code == 404
        response = _preview(client, _h(people), build_workbook(), customer.id, {"xyz": people["other_admin"].id})
        assert response.status_code == 422

    def test_import_routes_are_not_mcp_tools(self):
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS

        assert PART_CHANGE_IMPORT_OPERATIONS <= set(EXCLUDED_OPERATIONS)
        tools = {
            (tool.method, tool.path)
            for tool in build_catalog(
                app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES
            )
        }
        assert not PART_CHANGE_IMPORT_OPERATIONS & tools
        assert ("GET", "/api/v1/parts/{part_id}/change-log/export") in tools


# --------------------------------------------------------------------------- export


def _export(client, headers, part_id: int, **params: Any):
    return client.get(f"{API}/parts/{part_id}/change-log/export", headers=headers, params=params)


class TestExport:
    def test_layout_continuations_and_hardening(self, client, db_session, people, customer):
        _import(client, people, build_workbook(), customer.id, {"xyz": people["manager"].id})
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        response = _export(client, _h(people, "quality"), unit.id)
        assert response.status_code == 200, response.text
        assert "ZZ-100-TEST-A-Rev0-change-log.xlsx" in response.headers["content-disposition"]
        worksheet = load_workbook(io.BytesIO(response.content)).active
        assert worksheet["A1"].value == "UNIT CHANGE LOG" and worksheet["C3"].value == "Rev. 0"
        assert {str(merged) for merged in worksheet.merged_cells.ranges} == {"G4:I4", "J4:K4", "L4:N4", "O4:R4"}
        assert worksheet.freeze_panes == "G6"
        column_a = [worksheet.cell(row=row, column=1).value for row in range(6, worksheet.max_row + 1)]
        assert column_a == [1, "7-1", "7-2", 9]
        # One change and one suggestion on the same item share the item's row.
        assert [worksheet.cell(row=9, column=column).value for column in (2, 7, 12, 15)] == [
            "Hardware",
            "Changed bolt grade",
            "Use a longer bolt",
            "Approved",
        ]
        texts = {worksheet.cell(row=row, column=7).value for row in range(6, worksheet.max_row + 1)}
        assert {"Moved hole 1 in.", "Changed bolt grade"} <= texts
        for row in worksheet.iter_rows():
            for cell in row:
                assert cell.data_type != "f"
        audit = db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").order_by(AuditLog.id.desc()).first()
        assert audit is not None

    def test_a_second_change_goes_on_a_continuation_row(self, client, db_session, people, customer):
        rows = [
            _row(A=1, D=1, F="PLATE", G="First", H=D1, I="xyz"),
            _row(A=1, G="Second", H=D2, I="xyz"),
        ]
        _import(client, people, build_workbook(rows=rows), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        worksheet = load_workbook(io.BytesIO(_export(client, _h(people, "admin"), unit.id).content)).active
        assert [worksheet.cell(row=row, column=1).value for row in (6, 7)] == [1, 1]
        assert worksheet["F6"].value and worksheet["F7"].value is None  # continuation: B-F blank
        assert [worksheet["G6"].value, worksheet["G7"].value] == ["First", "Second"]

    def test_a_formula_looking_entry_is_a_string(self, client, db_session, people, customer):
        rows = [_row(A=1, D=1, F="PLATE", G="=1+1 moved", H=D1, I="xyz")]
        _import(client, people, build_workbook(rows=rows), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        worksheet = load_workbook(io.BytesIO(_export(client, _h(people, "admin"), unit.id).content)).active
        assert worksheet["G6"].value == "=1+1 moved" and worksheet["G6"].data_type == "s"

    @pytest.mark.parametrize(
        "role, expected",
        [("admin", 200), ("manager", 200), ("quality", 200), ("granted_operator", 200), ("operator", 403)],
    )
    def test_gate(self, client, db_session, people, customer, role, expected):
        _import(client, people, build_workbook(rows=[_row(A=1, D=1, F="PLATE")]), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        assert _export(client, _h(people, role), unit.id).status_code == expected

    @pytest.mark.parametrize("extra", [{"scope": "read_only"}, {"scope": "read_only", "ai_external": True}])
    def test_a_narrowed_token_is_refused_the_file(self, client, db_session, people, customer, extra):
        _import(client, people, build_workbook(rows=[_row(A=1, D=1, F="PLATE")]), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        headers = _api_token_headers(client, people, make_user(db_session, role=UserRole.ADMIN), **extra)
        assert _export(client, headers, unit.id).status_code == 403

    def test_another_companys_part_is_404(self, client, db_session, people, customer):
        _import(client, people, build_workbook(rows=[_row(A=1, D=1, F="PLATE")]), customer.id)
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        assert _export(client, _h(people, "other_admin"), unit.id).status_code == 404

    def test_round_trip_an_export_previews_with_nothing_to_write(self, client, db_session, people, customer):
        _import(client, people, build_workbook(), customer.id, {"xyz": people["manager"].id})
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-100-TEST-A").one()
        exported = _export(client, _h(people, "admin"), unit.id).content
        response = _preview(client, _h(people), exported, customer.id, {"xyz": people["manager"].id})
        assert response.status_code == 200, response.text
        (sheet,) = response.json()["sheets"]
        assert sheet["errors"] == [], sheet["errors"]
        assert sheet["counts"]["entries_new"] == 0 and sheet["counts"]["lines_to_add"] == 0
        assert {entry["outcome"] for entry in sheet["entries"]} == {"already_imported"}
