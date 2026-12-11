"""PR 4d brief, test matrix -- the READER rows and the archive caps (pure: no database).

Built over the brief's synthetic fixture (``change_log_workbook_kit.fixture_workbook``): sheet 1
``ZZ-100-TEST-A Rev. 0`` with every group, items 1 / 2-1 / 2-2 / 3a / 4-a, a whitespace-only G, a
reminder and a cell comment; sheet 2 with an int 304 in C, a bare SPLICED heading and an empty G2;
sheet 3 with a G2 formula. Every value is fictitious.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from app.services import part_change_import_service as importer
from app.services.import_service import MAX_IMPORT_FILE_BYTES, ImportFileError
from app.services.part_change_export_service import HEADERS
from tests.api.change_log_workbook_kit import D1, D2, SheetSpec, build, fixture_rows, fixture_workbook, row

pytestmark = [pytest.mark.unit]

TODAY = date(2026, 12, 10)


def read(content: bytes):
    return importer.read_workbook(content, today=TODAY)


def one(content: bytes):
    (sheet,) = read(content).sheets
    return sheet


def _rewrite_sheet_xml(content: bytes, **cells: str) -> bytes:
    """Rewrite the stored ``<v>`` of numeric cells on sheet 1 (e.g. ``A6="21.0"``), byte-for-byte otherwise."""
    source = zipfile.ZipFile(io.BytesIO(content))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                text = data.decode()
                for ref, value in cells.items():
                    text, count = re.subn(rf'(<c r="{ref}"[^>]*>)<v>[^<]*</v>', rf"\g<1><v>{value}</v>", text)
                    assert count == 1, ref
                data = text.encode()
            target.writestr(info, data)
    return buffer.getvalue()


def error_text(sheet) -> str:
    return " | ".join(issue.message for issue in sheet.errors)


def held_errors(sheet) -> str:
    """Errors the reader holds on a group (raised only if that group would be written)."""
    return " | ".join(
        issue.message
        for line in sheet.rows
        for group in (line.eng, line.sug)
        if group is not None
        for issue in group.errors
    )


# --------------------------------------------------------------------------- the full fixture


class TestFixture:
    def test_all_three_sheets_read_clean(self):
        workbook = read(fixture_workbook())
        assert [sheet.name for sheet in workbook.sheets] == [
            "ZZ-100-TEST-A Rev. 0",
            "ZZ-200-TEST-A Rev. 0",
            "ZZ-300-TEST-A Rev. 0",
        ]
        assert all(sheet.errors == [] for sheet in workbook.sheets), [error_text(s) for s in workbook.sheets]
        assert workbook.skipped_sheets == []

    def test_sheet_one_rows_and_groups(self):
        sheet = read(fixture_workbook()).sheets[0]
        assert [line.find for line in sheet.rows] == ["1", "2-1", "2-2", "3a", "4-a", "5", "6"]
        assert all(line.is_line for line in sheet.rows)
        first = sheet.rows[0]
        assert first.eng is not None and first.eng.text == "Moved hole 1 in."
        assert (first.eng.on, first.eng.initials) == (D1.date(), "xyz")
        assert (first.eng.verified_on, first.eng.verified_initials) == (D2.date(), "abc")
        assert first.thickness == "0.25" and first.material == "A36"
        # A whitespace-only G is blank: no group and no error.
        assert sheet.rows[3].eng is None
        bolt = sheet.rows[5]
        assert bolt.hardware and bolt.sug is not None and bolt.sug.status == "under_review"
        assert (bolt.sug.response_text, bolt.sug.response_on, bolt.sug.response_initials) == (
            "Checking stock",
            D2.date(),
            "abc",
        )
        assert [(r.row, r.find_number, r.column, r.text) for r in sheet.reminders] == [(12, "6", "L", "log it")]
        assert sheet.rows[6].sug is None

    def test_sheet_one_flags(self):
        sheet = read(fixture_workbook()).sheets[0]
        by_kind = {}
        for flag in sheet.flags:
            by_kind.setdefault(flag.kind, []).append(flag)
        # "an n-n or letter sub-item with E blank": 3a and 4-a, never 1 / 5 / 6 or the spliced 2-x.
        assert [flag.cell for flag in by_kind["sub_item_not_spliced"]] == ["E9", "E10"]
        splice = by_kind["splice_same_size"]
        assert len(splice) == 1 and "2-1, 2-2" in splice[0].message and "4 x 96" in splice[0].message
        comments = by_kind["cell_comment"]
        assert [(flag.cell, flag.row) for flag in comments] == [("B6", 6)]
        assert "Thicker plate than the print" in comments[0].message and "not imported" in comments[0].message

    def test_sheet_two_int_304_and_bare_spliced_heading(self):
        sheet = read(fixture_workbook()).sheets[1]
        assert sheet.errors == []
        assert [line.find for line in sheet.rows] == ["1-1", "1-2"]
        line = sheet.rows[0]
        assert line.material == "304" and line.spliced and line.quantity == 2.0

    def test_sheet_three_g2_formula_is_ignored(self):
        sheet = read(fixture_workbook()).sheets[2]
        assert sheet.errors == [] and (sheet.drawing, sheet.revision) == ("ZZ-300-TEST-A", "0")
        assert [line.find for line in sheet.rows] == ["1"]


# --------------------------------------------------------------------------- header block


class TestHeaderBlock:
    @pytest.mark.parametrize(
        "raw, expected",
        [("Rev. 0", "0"), ("Rev 0", "0"), ("rev.  B", "B"), ("REV.C", "C"), ("Rev. 12", "12")],
    )
    def test_revision_prefix_is_stripped(self, raw, expected):
        sheet = one(build(SheetSpec(revision=raw, rows=[row(A=1, D=1, F="X")], name="Sheet A")))
        assert sheet.errors == [] and sheet.revision == expected

    def test_an_unreadable_revision_refuses_the_sheet(self):
        sheet = one(build(SheetSpec(revision="Rev. ???", rows=[row(A=1, D=1, F="X")], name="Sheet A", a4="")))
        assert sheet.errors and "not a revision label" in error_text(sheet)

    def test_a_blank_c3_falls_back_to_a4_with_a_warning(self):
        spec = SheetSpec(revision=None, a4="ZZ-100-TEST-A  Rev. 2", rows=[row(A=1, D=1, F="X")], name="Sheet A")
        sheet = one(build(spec))
        assert sheet.errors == [] and sheet.revision == "2"
        assert any("C3 (the revision) is blank" in warning.message for warning in sheet.warnings)

    def test_a_blank_c2_falls_back_to_a4(self):
        spec = SheetSpec(drawing=None, a4="ZZ-100-TEST-A  Rev. 0", rows=[row(A=1, D=1, F="X")], name="Sheet A")
        sheet = one(build(spec))
        assert sheet.errors == [] and sheet.drawing == "ZZ-100-TEST-A"

    def test_drawing_and_revision_disagreements_are_flagged_and_c2_wins(self):
        spec = SheetSpec(
            a4="ZZ-999-TEST-A  Rev. 1",
            name="ZZ-888-TEST-A Rev. 3",
            rows=[row(A=1, D=1, F="X")],
        )
        sheet = one(build(spec))
        assert sheet.errors == [] and (sheet.drawing, sheet.revision) == ("ZZ-100-TEST-A", "0")
        kinds = sorted(flag.kind for flag in sheet.flags)
        assert kinds == ["drawing_mismatch", "drawing_mismatch", "revision_mismatch", "revision_mismatch"]

    def test_a_wrong_title_refuses_the_sheet_and_reads_no_rows(self):
        sheet = one(build(SheetSpec(title="PARTS LIST", rows=fixture_rows())))
        assert sheet.rows == [] and "UNIT CHANGE LOG" in error_text(sheet)

    @pytest.mark.parametrize(
        "column, label",
        [(0, "ITEM"), (4, "OUTSIDE"), (8, "NOTES"), (10, "WHO"), (13, "SIGNED"), (14, "STATE"), (17, "BY")],
    )
    def test_a_header_mismatch_refuses_the_sheet_never_shifts(self, column, label):
        headers = list(HEADERS)
        headers[column] = label
        sheet = one(build(SheetSpec(headers=headers, rows=fixture_rows())))
        assert sheet.errors and sheet.rows == []

    def test_a_shifted_header_block_is_refused(self):
        # Columns slid one to the right: the labels are all there, in the wrong places.
        headers = ["ITEM #"] + list(HEADERS)[:-1]
        sheet = one(build(SheetSpec(headers=headers, rows=fixture_rows())))
        assert sheet.errors and "column headings" in error_text(sheet) and sheet.rows == []

    def test_the_header_row_is_found_lower_in_rows_4_to_10(self):
        sheet = one(build(SheetSpec(header_row=7, rows=[row(A=1, D=1, F="X")])))
        assert sheet.errors == [] and [line.row for line in sheet.rows] == [8]


# --------------------------------------------------------------------------- data rows


class TestDataRows:
    def test_an_int_item_number_is_text(self):
        sheet = one(build(SheetSpec(rows=[row(A=21, D=1, F="X")])))
        assert sheet.rows[0].find == "21" and not sheet.flags

    def test_an_integral_float_item_number_is_read_with_a_warning_flag(self):
        # openpyxl writes 21.0 as <v>21</v>; Excel can store <v>21.0</v>, which reads back a float.
        content = _rewrite_sheet_xml(build(SheetSpec(rows=[row(A=21, D=1, F="X")])), A6="21.0")
        sheet = one(content)
        assert sheet.errors == [] and sheet.rows[0].find == "21"
        (flag,) = sheet.flags
        assert flag.kind == "float_item_number" and flag.cell == "A6"

    def test_a_fractional_float_item_number_is_an_error(self):
        sheet = one(build(SheetSpec(rows=[row(A=21.5, D=1, F="X")])))
        assert "is not an item number" in error_text(sheet)

    @pytest.mark.parametrize("find", ["18a", "37-a", "12-3", "UNIT"])
    def test_item_number_shapes(self, find):
        values = row(A=find, G="Changed", H=D1, I="xyz") if find == "UNIT" else row(A=find, D=1, F="X")
        sheet = one(build(SheetSpec(rows=[values])))
        assert sheet.errors == []
        assert sheet.rows[0].find == (None if find == "UNIT" else find)

    def test_a_duplicate_item_number_is_a_sheet_error(self):
        sheet = one(build(SheetSpec(rows=[row(A="7", D=1, F="X"), row(A=7, D=2, F="Y")])))
        assert "appears on rows 6 and 7" in error_text(sheet)

    def test_a_duplicate_differing_only_in_case_is_a_sheet_error(self):
        sheet = one(build(SheetSpec(rows=[row(A="7a", D=1, F="X"), row(A="7A", D=2, F="Y")])))
        assert "appears on rows 6 and 7" in error_text(sheet)

    def test_a_continuation_row_is_not_a_duplicate(self):
        rows = [row(A=7, D=1, F="X", G="First", H=D1, I="xyz"), row(A=7, G="Second", H=D2, I="xyz")]
        sheet = one(build(SheetSpec(rows=rows)))
        assert sheet.errors == [] and [(line.find, line.is_line) for line in sheet.rows] == [("7", True), ("7", False)]

    def test_formatting_past_the_data_is_ignored(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X")], styled_rows_past_data=150)))
        assert sheet.errors == [] and len(sheet.rows) == 1

    def test_reading_stops_at_the_first_blank_row(self):
        spec = SheetSpec(rows=[row(A=1, D=1, F="X"), row(), row(A=2, D=1, F="Y")])
        sheet = one(build(spec))
        assert [line.find for line in sheet.rows] == ["1"]

    def test_a_blank_item_number_with_content_in_g_to_r_is_a_row_error(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X"), row(L="Loose note", M=D1, N="xyz")])))
        assert "Row 7: A (item #) is blank" in error_text(sheet)

    def test_a_unit_row_with_item_details_is_an_error(self):
        sheet = one(build(SheetSpec(rows=[row(A="UNIT", D=1, F="X")])))
        assert "UNIT row carries no item details" in error_text(sheet)

    @pytest.mark.parametrize("value", ["", "SPLICED", "OUTSOURCED", "SPLICED / OUTSOURCED", "spliced/outsourced"])
    def test_e_values(self, value):
        sheet = one(build(SheetSpec(rows=[row(A="1-1", D=1, E=value or None, F="X")])))
        assert sheet.errors == []
        line = sheet.rows[0]
        assert line.spliced == ("SPLICED" in value.upper())
        assert line.outsourced == ("OUTSOURCED" in value.upper())

    def test_hardware_and_supplied_words(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, B="hardware", C="Supplied", D=3, F="NUT")])))
        line = sheet.rows[0]
        assert line.hardware and line.supplied and line.quantity == 3.0

    def test_a_blank_part_name_is_an_error(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, C="A36")])))
        assert "the part name is blank" in error_text(sheet)

    def test_the_row_cap_refuses_the_sheet(self, monkeypatch):
        monkeypatch.setattr(importer, "MAX_DATA_ROWS", 3)
        sheet = one(build(SheetSpec(rows=[row(A=n, D=1, F="X") for n in range(1, 6)])))
        assert "more than 3 item rows" in error_text(sheet)

    def test_the_row_cap_at_its_real_value(self):
        rows = [row(A=n, D=1, F="X") for n in range(1, importer.MAX_DATA_ROWS + 2)]
        sheet = one(build(SheetSpec(rows=rows)))
        assert f"more than {importer.MAX_DATA_ROWS} item rows" in error_text(sheet)

    def test_columns_past_r_are_never_read(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X")], extra_cells={"S6": "Stray", "Z6": "=1+1"})))
        assert sheet.errors == [] and sheet.rows[0].eng is None and sheet.rows[0].sug is None


# --------------------------------------------------------------------------- groups


class TestGroups:
    @pytest.mark.parametrize(
        "values, fragment",
        [
            (row(A=1, D=1, F="X", G="Changed", H=D1), "I is blank"),
            (row(A=1, D=1, F="X", L="Do it", N="xyz"), "M is blank"),
            (row(A=1, D=1, F="X", M=D1, N="xyz"), "L (the text) is blank"),
            (row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz", J=D2), "needs both J (date) and K (initials)"),
            (row(A=1, D=1, F="X", P="Agreed", Q=D2, R="abc"), "L (the suggestion) is blank"),
            (row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", P="Agreed", Q=D2), "R is blank"),
            (row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", Q=D2, R="abc"), "P (the response) is blank"),
            (row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", O="Pending"), "is not Open"),
        ],
    )
    def test_half_filled_or_orphan_groups_are_row_errors(self, values, fragment):
        sheet = one(build(SheetSpec(rows=[values])))
        assert fragment in error_text(sheet), error_text(sheet)

    @pytest.mark.parametrize(
        "word, status",
        [
            ("Open", "open"),
            ("under review", "under_review"),
            ("APPROVED", "approved"),
            ("Rejected", "rejected"),
        ],
    )
    def test_status_words(self, word, status):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", O=word)])))
        assert sheet.errors == [] and sheet.rows[0].sug.status == status

    def test_implemented_without_a_change_on_the_row_is_held_on_the_group(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", O="Implemented")])))
        assert sheet.errors == []
        assert "Implemented needs the change" in held_errors(sheet)

    def test_implemented_with_a_change_on_the_row_is_clean(self):
        values = row(A=1, D=1, F="X", G="Did it", H=D2, I="abc", L="Do it", M=D1, N="xyz", O="Implemented")
        sheet = one(build(SheetSpec(rows=[values])))
        assert sheet.errors == [] and held_errors(sheet) == ""
        assert sheet.rows[0].sug.status == "implemented"

    @pytest.mark.parametrize(
        "text",
        ["log it", "Log it!", "Something changed", "something was changed -- log it", "SOMETHING WAS CHANGED"],
    )
    def test_reminders_are_skipped_and_listed(self, text):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G=text)])))
        assert sheet.errors == [] and sheet.rows[0].eng is None
        assert [reminder.text for reminder in sheet.reminders] == [text]

    def test_reminder_text_with_a_date_and_initials_is_an_entry(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="log it", H=D1, I="xyz")])))
        assert sheet.reminders == [] and sheet.rows[0].eng is not None

    def test_reminder_text_with_only_a_date_is_a_row_error_not_a_reminder(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="log it", H=D1)])))
        assert sheet.reminders == [] and "I is blank" in error_text(sheet)

    def test_over_long_initials_are_held_on_the_group(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="x" * 21)])))
        assert sheet.errors == [] and "longer than 20" in held_errors(sheet)

    def test_initials_are_stripped(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="  xyz ")])))
        assert sheet.rows[0].eng.initials == "xyz"


# --------------------------------------------------------------------------- dates


class TestDates:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (datetime(2024, 3, 4, 13, 30), date(2024, 3, 4)),
            (date(2024, 3, 4), date(2024, 3, 4)),
            (45355, date(2024, 3, 4)),  # an Excel serial
            (45355.0, date(2024, 3, 4)),
            ("3/4/24", date(2024, 3, 4)),  # US m/d/yy, the sheet's own validation
            ("03/04/2024", date(2024, 3, 4)),
            ("12/31/2025", date(2025, 12, 31)),
        ],
    )
    def test_accepted_dates(self, value, expected):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=value, I="xyz")])))
        assert held_errors(sheet) == "" and sheet.rows[0].eng.on == expected

    @pytest.mark.parametrize("value", ["2024-03-04", "March 4", "4.3.24", "13/1/24", "2/30/24", "soon"])
    def test_ambiguous_or_unreadable_text_is_an_error(self, value):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=value, I="xyz")])))
        assert "is not a date" in held_errors(sheet)
        assert sheet.rows[0].eng.on is None

    @pytest.mark.parametrize("column", ["H", "J", "M", "Q"])
    def test_a_future_date_is_an_error_in_every_date_column(self, column):
        future = datetime(2027, 1, 1)
        cells = dict(A=1, D=1, F="X", G="Changed", H=D1, I="xyz", L="Do it", M=D1, N="xyz", O="Approved")
        cells.update(P="Agreed", Q=D2, R="abc", J=D2, K="abc")
        cells[column] = future
        sheet = one(build(SheetSpec(rows=[row(**cells)])))
        assert f"{column}6: 2027-01-01 is in the future" in held_errors(sheet)

    def test_today_is_not_the_future(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=datetime(2026, 12, 10), I="xyz")])))
        assert held_errors(sheet) == ""

    def test_a_date_before_2020_is_a_warning_not_an_error(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=datetime(2019, 6, 1), I="xyz")])))
        eng = sheet.rows[0].eng
        assert eng.errors == [] and eng.on == date(2019, 6, 1)
        assert any("before 2020" in warning.message for warning in eng.warnings)


# --------------------------------------------------------------------------- sheets


class TestSheets:
    @pytest.mark.parametrize("hidden_state", ["hidden", "veryHidden"])
    def test_hidden_sheets_are_skipped_never_read(self, hidden_state):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X")]),
            SheetSpec(drawing="ZZ-200-TEST-A", state=hidden_state, title="garbage"),
        )
        workbook = read(content)
        assert workbook.skipped_sheets == ["ZZ-200-TEST-A Rev. 0"]
        assert [sheet.name for sheet in workbook.sheets] == ["ZZ-100-TEST-A Rev. 0"]

    def test_a_comment_above_the_header_row_is_not_flagged(self):
        sheet = one(build(SheetSpec(rows=[row(A=1, D=1, F="X")], comments=[("C2", "Header note")])))
        assert not [flag for flag in sheet.flags if flag.kind == "cell_comment"]

    def test_comments_are_read_per_sheet(self):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X")], comments=[("F6", "First sheet note")]),
            SheetSpec(drawing="ZZ-200-TEST-A", rows=[row(A=1, D=1, F="Y")], comments=[("B6", "Second sheet note")]),
        )
        first, second = read(content).sheets
        assert [flag.message for flag in first.flags if flag.kind == "cell_comment"] == [
            "Comment on F6 (not imported): First sheet note"
        ]
        assert [flag.cell for flag in second.flags if flag.kind == "cell_comment"] == ["B6"]

    def test_the_sheet_cap(self, monkeypatch):
        monkeypatch.setattr(importer, "MAX_SHEETS", 2)
        content = build(*(SheetSpec(drawing=f"ZZ-{n}00-TEST-A") for n in range(1, 4)))
        with pytest.raises(ImportFileError, match="more than 2 sheets"):
            read(content)

    def test_the_sheet_cap_at_its_real_value(self):
        workbook = Workbook()
        for _ in range(importer.MAX_SHEETS):
            workbook.create_sheet()
        buffer = io.BytesIO()
        workbook.save(buffer)
        with pytest.raises(ImportFileError, match=f"more than {importer.MAX_SHEETS} sheets"):
            read(buffer.getvalue())


# --------------------------------------------------------------------------- archive caps (before openpyxl)


def _zip(entries, compression=zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


class TestArchiveCaps:
    def test_an_empty_file(self):
        with pytest.raises(ImportFileError, match="empty"):
            importer.check_xlsx_archive(b"")

    def test_an_oversized_file_is_refused_before_it_is_unzipped(self, monkeypatch):
        def explode(*args, **kwargs):  # pragma: no cover - must never run
            raise AssertionError("the archive was opened")

        monkeypatch.setattr(importer.zipfile, "ZipFile", explode)
        with pytest.raises(ImportFileError, match="larger than 10 MB"):
            importer.check_xlsx_archive(b"PK" + b"\0" * MAX_IMPORT_FILE_BYTES)

    def test_a_per_entry_compression_ratio_over_100(self):
        content = _zip(
            [("[Content_Types].xml", "<Types/>"), ("xl/workbook.xml", "<w/>"), ("xl/big.xml", b"A" * 2_000_000)]
        )
        with pytest.raises(ImportFileError, match="compressed beyond"):
            importer.check_xlsx_archive(content)

    def test_the_total_uncompressed_size(self, monkeypatch):
        monkeypatch.setattr(importer, "MAX_UNCOMPRESSED_BYTES", 1000)
        content = _zip(
            [("[Content_Types].xml", "<Types/>"), ("xl/workbook.xml", "<w/>"), ("xl/a.bin", b"x" * 2000)],
            compression=zipfile.ZIP_STORED,
        )
        with pytest.raises(ImportFileError, match="expands past"):
            importer.check_xlsx_archive(content)

    def test_entry_count_cap_exact_boundary(self):
        names = [("[Content_Types].xml", "<Types/>"), ("xl/workbook.xml", "<w/>")]
        names += [(f"x/{n}.xml", "<a/>") for n in range(importer.MAX_ZIP_ENTRIES - 2)]
        importer.check_xlsx_archive(_zip(names))  # exactly at the cap: fine
        with pytest.raises(ImportFileError, match="parts"):
            importer.check_xlsx_archive(_zip(names + [("x/extra.xml", "<a/>")]))

    @pytest.mark.parametrize("missing", ["xl/workbook.xml", "[Content_Types].xml"])
    def test_a_zip_that_is_not_a_workbook(self, missing):
        entries = [(name, "<a/>") for name in ("[Content_Types].xml", "xl/workbook.xml") if name != missing]
        with pytest.raises(ImportFileError, match="not an Excel workbook"):
            importer.check_xlsx_archive(_zip(entries))

    def test_a_docx_shaped_zip_is_refused(self):
        content = _zip([("[Content_Types].xml", "<Types/>"), ("word/document.xml", "<d/>")])
        with pytest.raises(ImportFileError):
            importer.check_xlsx_archive(content)

    def test_a_real_workbook_passes(self):
        importer.check_xlsx_archive(fixture_workbook())

    def test_a_malformed_workbook_is_a_file_error_not_a_crash(self):
        content = _zip([("[Content_Types].xml", "<Types/>"), ("xl/workbook.xml", "<not-closed")])
        with pytest.raises(ImportFileError):
            read(content)

    def test_an_xml_entity_bomb_in_a_comments_part_is_refused(self):
        """defusedxml: the comment parser must refuse entity expansion (billion laughs), not expand it."""
        base = fixture_workbook()
        bomb = (
            '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
            '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>'
            '<comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<commentList><comment ref="B6"><text><t>&lol2;</t></text></comment></commentList></comments>'
        )
        source = zipfile.ZipFile(io.BytesIO(base))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
            for info in source.infolist():
                data = source.read(info.filename)
                if "comments" in info.filename and info.filename.endswith(".xml"):
                    data = bomb.encode()
                target.writestr(info, data)
        with pytest.raises(ImportFileError):
            read(buffer.getvalue())
