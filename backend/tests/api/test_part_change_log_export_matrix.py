"""PR 4d brief, test matrix -- the EXPORT rows (``GET /parts/{id}/change-log/export``).

Layout and merges, the header block (G2 a computed value, never a formula), the STATUS dropdown
and the autofilter, continuation rows, formula hardening, sheet-title sanitizing, the gate matrix
(Supervisor / Viewer refused, the Engineering grant admitted, narrowed tokens 403), legacy
initials on an imported verification and response, a restricted document title in no cell,
withdrawn / superseded entries left off, the revision filter, the entry cap, the audit row, and
the round trip back through the importer. Synthetic data only.
"""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.document import Document, DocumentType
from app.models.part_change import PartChangeEntry
from app.models.user import UserRole
from app.services import part_change_export_service as exporter
from tests.api.change_log_workbook_kit import (  # noqa: F401 - fixtures are used by name
    API,
    D1,
    D2,
    D3,
    SheetSpec,
    api_token_headers,
    build,
    customer,
    fixture_workbook,
    headers_for,
    import_ok,
    make_customer,
    only_sheet,
    people,
    preview,
    row,
    unit,
)
from tests.api.kiosk_test_helpers import _next, make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def export(client, headers, part_id: int, **params):
    return client.get(f"{API}/parts/{part_id}/change-log/export", headers=headers, params=params)


def sheet_of(response):
    assert response.status_code == 200, response.text
    return load_workbook(io.BytesIO(response.content)).active


def all_text(worksheet) -> str:
    return " | ".join(str(cell.value) for line in worksheet.iter_rows() for cell in line if cell.value is not None)


def _rows(worksheet):
    return [[cell.value for cell in line] for line in worksheet.iter_rows(min_row=6, max_col=18)]


def _imported(client, db_session: Session, people, customer, rows, initials_map=None):
    import_ok(client, people, build(SheetSpec(rows=rows)), customer.id, initials_map)
    return unit(db_session)


# --------------------------------------------------------------------------- layout


class TestLayout:
    def test_header_block_merges_labels_and_widgets(self, client, db_session, people, customer):
        import_ok(client, people, fixture_workbook(), customer.id)
        worksheet = sheet_of(export(client, headers_for(people, "admin"), unit(db_session).id))
        assert worksheet.title == "ZZ-100-TEST-A Rev. 0"
        assert (worksheet["A1"].value, worksheet["C2"].value, worksheet["C3"].value) == (
            "UNIT CHANGE LOG",
            "ZZ-100-TEST-A",
            "Rev. 0",
        )
        assert worksheet["A4"].value == "ZZ-100-TEST-A  Rev. 0"
        assert {str(merged) for merged in worksheet.merged_cells.ranges} == {"G4:I4", "J4:K4", "L4:N4", "O4:R4"}
        assert [worksheet[ref].value for ref in ("G4", "J4", "L4", "O4")] == [
            label for _, _, label, _ in exporter.GROUPS
        ]
        assert [worksheet.cell(row=5, column=column).value for column in range(1, 19)] == list(exporter.HEADERS)
        assert worksheet.freeze_panes == "G6"
        assert worksheet.auto_filter.ref == f"A5:R{worksheet.max_row}"
        lists = [dv for dv in worksheet.data_validations.dataValidation if dv.type == "list"]
        assert len(lists) == 1 and lists[0].formula1 == '"Open,Under Review,Approved,Rejected,Implemented"'
        assert str(lists[0].sqref) == f"O6:O{worksheet.max_row}"
        # A band fill on the data rows (fills are cosmetic, but the layout carries them).
        assert worksheet["G6"].fill.fgColor.rgb.endswith("FCE4D6")

    def test_g2_is_the_latest_date_as_a_value_never_a_formula(self, client, db_session, people, customer):
        rows = [
            row(A=1, D=1, F="X", G="a", H=D1, I="xyz", J=D3, K="abc"),
            row(A=2, D=1, F="Y", L="b", M=D2, N="xyz", O="Approved", P="ok", Q=D2, R="abc"),
        ]
        worksheet = sheet_of(
            export(client, headers_for(people, "admin"), _imported(client, db_session, people, customer, rows).id)
        )
        assert worksheet["G2"].data_type != "f"
        assert worksheet["G2"].value.date() == D3.date()

    def test_g2_is_blank_with_no_entries(self, client, db_session, people, customer):
        worksheet = sheet_of(
            export(
                client,
                headers_for(people, "admin"),
                _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")]).id,
            )
        )
        assert worksheet["G2"].value is None

    def test_one_row_per_line_with_b_c_e_derived_words_only(self, client, db_session, people, customer):
        rows = [
            row(A=1, B=0.25, C="A36", D=2, F="PLATE"),
            row(A="2-1", D=1, E="SPLICED", F="RAIL"),
            row(A=3, D=1, E="OUTSOURCED", F="BRACKET"),
            row(A=4, C="SUPPLIED", D=1, F="MOTOR"),
            row(A=5, B="Hardware", D=8, F="BOLT"),
        ]
        worksheet = sheet_of(
            export(client, headers_for(people, "admin"), _imported(client, db_session, people, customer, rows).id)
        )
        got = [line[:6] for line in _rows(worksheet)]
        assert got == [
            [1, None, None, 2, None, "PLATE"],  # material is never stored (owner decision Q2)
            ["2-1", None, None, 1, "SPLICED", "RAIL"],
            [3, None, None, 1, "OUTSOURCED", "BRACKET"],
            [4, None, "SUPPLIED", 1, None, "MOTOR"],
            [5, "Hardware", None, 8, None, "BOLT"],
        ]

    def test_continuation_rows_for_extra_changes_and_suggestions(self, client, db_session, people, customer):
        rows = [
            row(A=1, D=1, F="PLATE", G="c1", H=D1, I="xyz", L="s1", M=D1, N="abc"),
            row(A=1, G="c2", H=D2, I="xyz", L="s2", M=D2, N="abc"),
            row(A=1, L="s3", M=D3, N="abc"),
        ]
        worksheet = sheet_of(
            export(client, headers_for(people, "admin"), _imported(client, db_session, people, customer, rows).id)
        )
        got = _rows(worksheet)
        assert [line[0] for line in got] == [1, 1, 1]
        assert [line[1:6] for line in got[1:]] == [[None] * 5, [None] * 5]  # B-F blank on a continuation
        assert [line[6] for line in got] == ["c1", "c2", None]
        assert [line[11] for line in got] == ["s1", "s2", "s3"]  # never joined into one cell

    def test_an_implemented_suggestion_sits_beside_its_change(self, client, db_session, people, customer):
        rows = [
            row(A=1, D=1, F="PLATE", G="c1", H=D1, I="xyz", L="s-other", M=D1, N="abc"),
            row(A=1, G="c2", H=D2, I="xyz", L="s-did", M=D1, N="abc", O="Implemented"),
        ]
        worksheet = sheet_of(
            export(client, headers_for(people, "admin"), _imported(client, db_session, people, customer, rows).id)
        )
        got = {line[6]: (line[11], line[14]) for line in _rows(worksheet)}
        assert got["c2"] == ("s-did", "Implemented")

    def test_a_whole_unit_entry_goes_on_a_unit_row_last(self, client, db_session, people, customer):
        rows = [row(A=1, D=1, F="PLATE"), row(A="UNIT", G="Repainted", H=D1, I="xyz")]
        worksheet = sheet_of(
            export(client, headers_for(people, "admin"), _imported(client, db_session, people, customer, rows).id)
        )
        assert [line[0] for line in _rows(worksheet)] == [1, "UNIT"]
        assert _rows(worksheet)[1][6] == "Repainted"

    @pytest.mark.parametrize("text", ["=HYPERLINK(\"http://x.test\",\"y\")", "+1+1", "-2+3", "@SUM(A1)", "=1+1"])
    def test_formula_looking_text_is_a_string_everywhere(self, client, db_session, people, customer, text):
        rows = [
            row(A=1, D=1, F=text, G=text, H=D1, I="xyz", L=text, M=D1, N="abc", O="Approved", P=text, Q=D2, R="abc")
        ]
        worksheet = sheet_of(
            export(client, headers_for(people, "admin"), _imported(client, db_session, people, customer, rows).id)
        )
        for line in worksheet.iter_rows():
            for cell in line:
                assert cell.data_type != "f", cell.coordinate
        assert worksheet["G6"].value == text and worksheet["L6"].value == text and worksheet["P6"].value == text


class TestSheetTitle:
    @pytest.mark.parametrize(
        "drawing, revision",
        [
            ("ZZ/100:TEST*[A]?", "0"),
            ("ZZ\\100-TEST-A", "B"),
            ("ZZ-100-TEST-A-WITH-A-VERY-LONG-SUFFIX", "12"),
            ("[]:*?/\\", "0"),
        ],
    )
    def test_titles_are_sanitized_and_cut(self, drawing, revision):
        title = exporter.sheet_title(drawing, revision)
        assert title and len(title) <= 31
        assert not set("[]:*?/\\") & set(title)

    def test_the_built_workbook_uses_the_sanitized_title_and_opens(self):
        sheet = exporter.ChangeLogSheet(drawing_number="ZZ/100:TEST*[A]?-AND-A-LONG-TAIL", revision="0")
        worksheet = load_workbook(io.BytesIO(exporter.build_change_log_workbook(sheet))).active
        assert worksheet.title == exporter.sheet_title(sheet.drawing_number, "0")
        assert worksheet["C2"].value == "ZZ/100:TEST*[A]?-AND-A-LONG-TAIL"  # the cell keeps the real number

    def test_the_pure_builder_hardens_a_formula_in_the_drawing_number(self):
        sheet = exporter.ChangeLogSheet(drawing_number="=cmd|' /C calc'!A0", revision="0")
        worksheet = load_workbook(io.BytesIO(exporter.build_change_log_workbook(sheet))).active
        for line in worksheet.iter_rows():
            for cell in line:
                assert cell.data_type != "f", cell.coordinate


# --------------------------------------------------------------------------- people on the sheet


class TestInitials:
    def test_imported_verification_and_response_keep_their_legacy_initials(self, client, db_session, people, customer):
        rows = [
            row(A=1, D=1, F="X", G="c", H=D1, I="xyz", J=D2, K="abc"),
            row(A=2, D=1, F="Y", L="s", M=D1, N="qrs", O="Rejected", P="No", Q=D2, R="abc"),
        ]
        # Even mapped to a user, the sheet's initials are what the export shows.
        part = _imported(client, db_session, people, customer, rows, {"abc": people["quality"].id})
        got = _rows(sheet_of(export(client, headers_for(people, "admin"), part.id)))
        assert got[0][6:11] == ["c", got[0][7], "xyz", got[0][9], "abc"]
        assert got[0][7].date() == D1.date() and got[0][9].date() == D2.date()
        assert got[1][11:18] == ["s", got[1][12], "qrs", "Rejected", "No", got[1][16], "abc"]

    def test_an_app_entered_entry_shows_its_authors_name(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")])
        typed = client.post(
            f"{API}/part-change-log",
            headers=headers_for(people, "admin"),
            json={
                "part_id": part.id,
                "kind": "engineering_change",
                "description": "Typed in the app",
                "occurred_on": "2024-03-04",
                "find_number": "1",
            },
        )
        assert typed.status_code in (200, 201), typed.text
        got = _rows(sheet_of(export(client, headers_for(people, "admin"), part.id)))
        assert got[0][6] == "Typed in the app" and got[0][8] == people["admin"].full_name


# --------------------------------------------------------------------------- what is left off


class TestLeftOff:
    def test_a_restricted_document_title_appears_in_no_cell(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")])
        document = Document(
            document_number=f"DOC-ZZ-{_next():05d}",
            title="ZZ withheld drawing title",
            document_type=DocumentType.DRAWING,
            access_level="restricted",
            company_id=1,
        )
        db_session.add(document)
        db_session.commit()
        typed = client.post(
            f"{API}/part-change-log",
            headers=headers_for(people, "admin"),
            json={
                "part_id": part.id,
                "kind": "engineering_change",
                "description": "Linked to a drawing",
                "occurred_on": "2024-03-04",
                "find_number": "1",
                "document_id": document.id,
            },
        )
        assert typed.status_code in (200, 201), typed.text
        for who in ("admin", "granted_operator", "quality"):
            response = export(client, headers_for(people, who), part.id)
            worksheet = sheet_of(response)
            assert "Linked to a drawing" in all_text(worksheet)
            assert "withheld" not in all_text(worksheet)
            assert b"withheld" not in response.content  # not in any package part (doc props included)

    def test_withdrawn_and_superseded_entries_are_left_off(self, client, db_session, people, customer):
        rows = [
            row(A=1, D=1, F="X", G="keep", H=D1, I="xyz"),
            row(A=2, D=1, F="Y", G="withdrawn one", H=D1, I="xyz"),
            row(A=3, D=1, F="Z", G="superseded one", H=D1, I="xyz"),
        ]
        part = _imported(client, db_session, people, customer, rows)
        entries = {
            e.description: e for e in db_session.query(PartChangeEntry).filter(PartChangeEntry.part_id == part.id)
        }
        entries["withdrawn one"].status = "withdrawn"
        entries["superseded one"].status = "superseded"
        db_session.commit()
        text = all_text(sheet_of(export(client, headers_for(people, "admin"), part.id)))
        assert "keep" in text and "withdrawn one" not in text and "superseded one" not in text

    def test_the_revision_filter(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X", G="at rev 0", H=D1, I="xyz")])
        entry = db_session.query(PartChangeEntry).filter(PartChangeEntry.part_id == part.id).one()
        assert entry.part_revision == "0"
        both = sheet_of(export(client, headers_for(people, "admin"), part.id))
        assert "at rev 0" in all_text(both)
        zero = sheet_of(export(client, headers_for(people, "admin"), part.id, revision="0"))
        assert "at rev 0" in all_text(zero) and zero["C3"].value == "Rev. 0"
        other = export(client, headers_for(people, "admin"), part.id, revision="B")
        assert "at rev 0" not in all_text(sheet_of(other))
        assert sheet_of(other)["C3"].value == "Rev. B"
        assert "Rev" in other.headers["content-disposition"]
        lower = export(client, headers_for(people, "admin"), part.id, revision="b")
        assert sheet_of(lower)["C3"].value == "Rev. B" and "RevB" in lower.headers["content-disposition"]

    def test_over_the_entry_cap_is_400_never_truncated(self, client, db_session, people, customer, monkeypatch):
        rows = [row(A=n, D=1, F="X", G=f"c{n}", H=D1, I="xyz") for n in range(1, 4)]
        part = _imported(client, db_session, people, customer, rows)
        monkeypatch.setattr(exporter, "MAX_EXPORT_ENTRIES", 2)
        before = db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count()
        response = export(client, headers_for(people, "admin"), part.id)
        assert response.status_code == 400
        assert db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count() == before


# --------------------------------------------------------------------------- gates and audit


class TestGatesAndAudit:
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("admin", 200),
            ("manager", 200),
            ("quality", 200),
            ("granted_operator", 200),
            ("granted_supervisor", 200),
            ("supervisor", 403),
            ("operator", 403),
            ("viewer", 403),
        ],
    )
    def test_gate_matrix(self, client, db_session, people, customer, role, expected):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")])
        assert export(client, headers_for(people, role), part.id).status_code == expected

    @pytest.mark.parametrize(
        "extra, expected",
        [({}, 200), ({"scope": "read_only"}, 403), ({"scope": "read_only", "ai_external": True}, 403)],
    )
    def test_tokens(self, client, db_session, people, customer, extra, expected):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")])
        headers = api_token_headers(client, people, make_user(db_session, role=UserRole.MANAGER), **extra)
        assert export(client, headers, part.id).status_code == expected

    def test_an_export_writes_one_export_audit_row_before_the_file(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X", G="c", H=D1, I="xyz")])
        before = db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count()
        response = export(client, headers_for(people, "quality"), part.id, revision="0")
        assert response.status_code == 200
        db_session.expire_all()
        rows = db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").order_by(AuditLog.id).all()
        assert len(rows) == before + 1
        assert rows[-1].user_id == people["quality"].id and rows[-1].company_id == 1

    def test_a_refused_export_writes_no_audit_row(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")])
        before = db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count()
        assert export(client, headers_for(people, "operator"), part.id).status_code == 403
        assert db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count() == before

    def test_another_companys_part_is_404_and_unaudited(self, client, db_session, people, customer):
        foreign = make_customer(db_session, company_id=2)
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), foreign.id, key="other_admin")
        theirs = unit(db_session, company_id=2)
        before = db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count()
        assert export(client, headers_for(people, "admin"), theirs.id).status_code == 404
        assert db_session.query(AuditLog).filter(AuditLog.action == "EXPORT").count() == before

    def test_a_soft_deleted_part_still_exports(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X", G="c", H=D1, I="xyz")])
        part.is_deleted = True
        db_session.commit()
        assert "c" in [line[6] for line in _rows(sheet_of(export(client, headers_for(people, "admin"), part.id)))]

    def test_the_filename(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X")])
        disposition = export(client, headers_for(people, "admin"), part.id).headers["content-disposition"]
        assert disposition.startswith("attachment") and "ZZ-100-TEST-A-Rev0-change-log.xlsx" in disposition


# --------------------------------------------------------------------------- round trip


class TestRoundTrip:
    def test_the_full_fixture_round_trips_with_nothing_to_write(self, client, db_session, people, customer):
        import_ok(client, people, fixture_workbook(), customer.id, {"abc": people["quality"].id})
        exported = export(client, headers_for(people, "admin"), unit(db_session).id).content
        sheet = only_sheet(preview(client, headers_for(people), exported, customer.id, {"abc": people["quality"].id}))
        assert sheet["errors"] == [] and sheet["status"] == "ok"
        assert sheet["counts"]["entries_new"] == 0 and sheet["counts"]["lines_to_add"] == 0
        assert {entry["outcome"] for entry in sheet["entries"]} == {"already_imported"}

    def test_app_entered_entries_round_trip_as_already_recorded(self, client, db_session, people, customer):
        part = _imported(client, db_session, people, customer, [row(A=1, D=1, F="X", G="imported", H=D1, I="xyz")])
        for kind, text in (("engineering_change", "typed change"), ("floor_suggestion", "typed suggestion")):
            typed = client.post(
                f"{API}/part-change-log",
                headers=headers_for(people, "admin"),
                json={
                    "part_id": part.id,
                    "kind": kind,
                    "description": text,
                    "occurred_on": date(2024, 3, 6).isoformat(),
                    "find_number": "1",
                },
            )
            assert typed.status_code in (200, 201), typed.text
        exported = export(client, headers_for(people, "admin"), part.id).content
        sheet = only_sheet(preview(client, headers_for(people), exported, customer.id))
        assert sheet["errors"] == []
        outcomes = {entry["description"]: entry["outcome"] for entry in sheet["entries"]}
        assert outcomes == {
            "imported": "already_imported",
            "typed change": "already_recorded",
            "typed suggestion": "already_recorded",
        }
