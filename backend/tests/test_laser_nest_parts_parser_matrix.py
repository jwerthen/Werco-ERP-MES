"""PR 6a parser matrix: every parser row of the brief's Tests section (pure; no database).

Every PDF is SYNTHETIC -- built here with reportlab from fictitious values (unit drawing
ZZ-100-TEST-A, CNC 99001). Nothing reads a real nest report.

The rules held here:
* the find number is read only from one ``ITEM <n>`` token; a dash is noise (flagged), a
  reference cut at the 40-character print width on its find token is never trusted;
* quantities are the printed integers; Sheet / runs is per-run only when it divides exactly;
* both reader modes (plain and layout) yield the same rows from the same PDF;
* a read failure of any kind (timeout, too large, crash, missing file) is a WARNING -- the
  wrapper never raises, so a preview or import is never failed by its parts table.
"""

import io

import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

import app.services.laser_nest_parts_table as table
import app.services.pdf_text_reader as pdf_text_reader
from app.services.laser_nest_parts_table import (
    FLAG_AMBIGUOUS,
    FLAG_DASH,
    FLAG_NO_FIND,
    FLAG_REFERENCE_CUT,
    FLAG_TRUNCATED,
    MAX_ROWS,
    REFERENCE_PRINT_WIDTH,
    parse_find_number,
    parse_nest_report_text,
    read_nest_report,
    read_nest_report_file,
)
from app.services.pdf_text_reader import PdfReadError, PdfReadLimits

pytestmark = pytest.mark.unit

JOB = "ZZ-100-TEST-A-JOB000001"
CNC = "99001"
HEADER = "# Reference Sheet Total Missing Weight Dimensions"
ROWS = [
    ("1", "TEST-A_ITEM -7_ZZ BRACKET", "6", "12", "0"),
    ("2", "ANGLE _ITEM 120-1_QTY 2 PER UN-TEST-A", "9", "18", "0"),
    ("3", "TEST-A_ITEM 12A_ZZ PLATE END 4", "3", "6", "0"),
]


def page(*rows: str, runs: int = 3, header: bool = True, job: str = JOB) -> str:
    lines = [f"Job {job}", f"Ref R-1 Quantity {runs}", f"CNC {CNC} 120.000 x 60.000 x 0.250 12/01/2026"]
    if header:
        lines.append(HEADER)
    lines.extend(rows)
    return "\n".join(lines)


def plain_row(label: int, reference: str, sheet: int = 3, total: int = 6, missing: int = 0) -> str:
    """A plain-mode row: ``... 4.000 2.000x`` (no spaces around the x)."""
    return f"{label} {reference} {sheet} {total} {missing} 0.5 4.000 2.000x"


def layout_row(label: int, reference: str, sheet: int = 3, total: int = 6, missing: int = 0) -> str:
    """A layout-mode row: wide gaps and a free-standing ``x``."""
    return f"  {label}   {reference}      {sheet}     {total}     {missing}     0.5    4.000  x  2.000"


def nest_pdf(rows=ROWS, *, runs: int = 3) -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    pdf.setFont("Helvetica", 9)
    y = [740]

    def line(*cols):
        for x, text in cols:
            pdf.drawString(x, y[0], text)
        y[0] -= 14

    line((40, "Job"), (90, JOB))
    line((40, "Ref"), (90, "R-1"), (300, "Quantity"), (360, str(runs)))
    line((40, "CNC"), (90, CNC), (150, "120.000 x 60.000 x 0.250"), (330, "12/01/2026"))
    y[0] -= 10
    line((40, "#"), (60, "Reference"), (300, "Sheet"), (340, "Total"), (380, "Missing"), (430, "Weight"))
    pdf.drawString(480, y[0] + 14, "Dimensions")
    for label, reference, sheet, total, missing in rows:
        line(
            (40, label),
            (60, reference),
            (300, sheet),
            (340, total),
            (380, missing),
            (430, "1.25"),
            (480, "4.000"),
            (510, "x"),
            (520, "2.000"),
        )
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _child_pages(content: bytes, *, layout: bool) -> list:
    """The child's page text, produced in-process through the same function the child runs."""
    import json

    out = io.StringIO()
    pdf_text_reader.stream_pages(
        content, max_pages=5, max_page_chars=60_000, max_total_chars=120_000, out=out, layout=layout
    )
    pages = []
    for record in out.getvalue().splitlines():
        decoded = json.loads(record)
        if "text" in decoded:
            pages.append(decoded["text"])
    return pages


# --------------------------------------------------------------------------- #
# Find numbers
# --------------------------------------------------------------------------- #
class TestFindNumber:
    @pytest.mark.parametrize(
        "reference, expected",
        [
            ("TEST-A_ITEM -7_ZZ BRACKET", ("7", (FLAG_DASH,))),
            ("TEST-A_ITEM - 7_ZZ BRACKET", ("7", (FLAG_DASH,))),
            ("ANGLE _ITEM 120-1_QTY 2 PER UN", ("120-1", ())),
            ("TEST-A_ITEM 12A_ZZ PLATE", ("12A", ())),
            ("TEST-A_item 12a_ZZ PLATE", ("12A", ())),  # case-insensitive, normalized upper
            ("TEST-A_ITEM 12", ("12", ())),  # at the end of a SHORT reference: trusted
            ("TEST-A_ITEM 12AB_ZZ PLATE", (None, (FLAG_NO_FIND,))),  # never read as 12A or 12
            ("TEST-A_ZZ PLATE END 4", (None, (FLAG_NO_FIND,))),  # a bare trailing number is not a find #
            ("", (None, (FLAG_NO_FIND,))),
            ("TEST-A_ITEM 3_ITEM 4", (None, (FLAG_AMBIGUOUS,))),
        ],
    )
    def test_matrix(self, reference, expected):
        assert parse_find_number(reference) == expected

    def test_a_find_token_ending_a_reference_at_the_print_width_is_flagged(self):
        reference = "ZZ-100-TEST-A_PLATE".ljust(REFERENCE_PRINT_WIDTH - len("_ITEM 1"), "X") + "_ITEM 1"
        assert len(reference) == REFERENCE_PRINT_WIDTH
        number, flags = parse_find_number(reference)
        assert number == "1" and FLAG_TRUNCATED in flags

    def test_one_character_short_of_the_print_width_is_trusted(self):
        reference = "ZZ-100-TEST-A_PLATE".ljust(REFERENCE_PRINT_WIDTH - 1 - len("_ITEM 1"), "X") + "_ITEM 1"
        assert len(reference) == REFERENCE_PRINT_WIDTH - 1
        assert parse_find_number(reference) == ("1", ())

    def test_a_find_token_inside_a_long_reference_is_trusted(self):
        reference = "TEST-A_ITEM 7_" + "ZZ LONG DESCRIPTION".ljust(REFERENCE_PRINT_WIDTH, "X")
        assert len(reference) > REFERENCE_PRINT_WIDTH
        assert parse_find_number(reference) == ("7", ())

    def test_a_truncated_row_is_never_proposable(self):
        reference = "ZZ-100-TEST-A_PLATE".ljust(REFERENCE_PRINT_WIDTH - len("_ITEM 1"), "X") + "_ITEM 1"
        [row] = parse_nest_report_text([page(plain_row(1, reference))]).rows
        assert row.find_number == "1"
        assert FLAG_TRUNCATED in row.flags and FLAG_REFERENCE_CUT in row.flags
        assert row.proposable is False

    @pytest.mark.parametrize("reference", ["TEST-A_ZZ NO TOKEN", "TEST-A_ITEM 3_ITEM 4"])
    def test_zero_or_two_item_tokens_are_not_proposable(self, reference):
        [row] = parse_nest_report_text([page(plain_row(1, reference))]).rows
        assert row.find_number is None and row.proposable is False


# --------------------------------------------------------------------------- #
# Rows and quantities
# --------------------------------------------------------------------------- #
class TestRows:
    def test_header_block_is_read(self):
        parse = parse_nest_report_text([page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET"))])
        assert (parse.job, parse.cnc_number, parse.runs) == (JOB, CNC, 3)
        assert (parse.sheet_x, parse.sheet_y, parse.thickness) == ("120.000", "60.000", "0.250")
        assert parse.text_found and parse.table_found and parse.warnings == []

    def test_a_reference_ending_in_a_bare_number_keeps_its_quantities(self):
        """The trailing ``4`` belongs to the reference, not to the Sheet column."""
        for row_text in (
            plain_row(1, "TEST-A_ITEM 12_ZZ PLATE END 4", 3, 6, 0),
            layout_row(1, "TEST-A_ITEM 12_ZZ PLATE END 4", 3, 6, 0),
        ):
            [row] = parse_nest_report_text([page(row_text)]).rows
            assert row.reference_raw == "TEST-A_ITEM 12_ZZ PLATE END 4"
            assert (row.sheet_qty, row.total_qty, row.missing_qty) == (3, 6, 0)
            assert row.find_number == "12" and row.description == "ZZ PLATE END 4"

    def test_label_is_not_a_find_number_and_quantities_are_integers(self):
        [row] = parse_nest_report_text([page(plain_row(9, "TEST-A_ITEM -7_ZZ BRACKET", 6, 12, 0))]).rows
        assert row.label_no == 9 and row.row_index == 1 and row.find_number == "7"
        assert (row.sheet_qty, row.total_qty, row.qty_per_run) == (6, 12, 2)

    def test_stated_quantity_per_unit(self):
        [row] = parse_nest_report_text([page(plain_row(1, "ANGLE _ITEM 120-1_QTY 2 PER UN-TEST-A"))]).rows
        assert row.stated_qty_per_unit == 2

    def test_sheet_not_divisible_by_runs_is_never_rounded(self):
        parse = parse_nest_report_text([page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET", 4, 12, 0))])
        assert parse.rows[0].qty_per_run is None
        assert any("do not divide evenly over 3 runs" in warning for warning in parse.warnings)

    def test_sheet_greater_than_total_warns(self):
        parse = parse_nest_report_text([page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET", 9, 6, 0))])
        assert parse.rows[0].sheet_qty == 9
        assert any("job total is 6" in warning for warning in parse.warnings)

    def test_missing_greater_than_zero_warns(self):
        parse = parse_nest_report_text([page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET", 3, 6, 2))])
        assert parse.rows[0].missing_qty == 2
        assert any("2 pieces were not placed" in warning for warning in parse.warnings)

    def test_unread_runs_leaves_per_run_unknown(self):
        text = "\n".join([f"Job {JOB}", HEADER, plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET")])
        parse = parse_nest_report_text([text])
        assert parse.runs is None and parse.rows[0].qty_per_run is None
        assert any("Quantity (runs)" in warning for warning in parse.warnings)
        assert any("CNC line" in warning for warning in parse.warnings)

    def test_a_header_with_no_rows(self):
        parse = parse_nest_report_text([page()])
        assert parse.table_found and parse.rows == []
        assert "The parts table has no rows." in parse.warnings

    def test_no_header_means_no_table(self):
        parse = parse_nest_report_text([page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET"), header=False)])
        assert parse.table_found is False and parse.rows == []
        assert "No parts table was found in the PDF." in parse.warnings

    def test_no_text_layer(self):
        parse = parse_nest_report_text(["", "   \n"])
        assert parse.text_found is False and parse.rows == []
        assert any("no text layer" in warning for warning in parse.warnings)

    def test_the_table_ends_at_its_first_non_row_line(self):
        parse = parse_nest_report_text(
            [page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET"), "Printed by xyz", plain_row(2, "TEST-A_ITEM 8_ZZ"))]
        )
        assert [row.find_number for row in parse.rows] == ["7"]

    def test_a_repeated_header_on_a_later_page_continues_the_table_and_warns(self):
        first = page(plain_row(1, "TEST-A_ITEM 7_ZZ BRACKET"), "Page 1 of 2")
        second = "\n".join([HEADER, plain_row(2, "TEST-A_ITEM 8_ZZ GUSSET"), "garbage footer line"])
        parse = parse_nest_report_text([first, second])
        assert [(row.row_index, row.find_number) for row in parse.rows] == [(1, "7"), (2, "8")]
        assert any("header appears more than once" in warning for warning in parse.warnings)
        # After a repeated header, an unreadable line is reported rather than silently ending the table.
        assert any("could not be read" in warning and "garbage footer" in warning for warning in parse.warnings)

    def test_rows_are_capped(self):
        rows = [plain_row(i, f"TEST-A_ITEM {i}_ZZ") for i in range(1, MAX_ROWS + 6)]
        parse = parse_nest_report_text([page(*rows)])
        assert len(parse.rows) == MAX_ROWS
        assert any(f"more than {MAX_ROWS} rows" in warning for warning in parse.warnings)

    def test_an_overlong_line_is_never_matched(self):
        parse = parse_nest_report_text([page("1 " + "X" * 500 + " 3 6 0 0.5 4.000 2.000x")])
        assert parse.rows == []


# --------------------------------------------------------------------------- #
# Reader: both modes, end to end, and every failure is a warning
# --------------------------------------------------------------------------- #
class TestReader:
    def test_both_reading_modes_yield_the_same_rows(self):
        """The row parser accepts the plain-mode line shape (``4.000 2.000x``) and the layout-mode one
        (``4.000  x  2.000``) and reads the same rows from each."""
        references = [reference for _label, reference, *_rest in ROWS]
        quantities = [(int(sheet), int(total), int(missing)) for *_head, sheet, total, missing in ROWS]
        plain = parse_nest_report_text(
            [page(*(plain_row(i, ref, *qty) for i, (ref, qty) in enumerate(zip(references, quantities), 1)))]
        )
        layout = parse_nest_report_text(
            [page(*(layout_row(i, ref, *qty) for i, (ref, qty) in enumerate(zip(references, quantities), 1)))]
        )
        assert [row.as_dict() for row in plain.rows] == [
            {**row.as_dict(), "dim_x_raw": "4.000", "dim_y_raw": "2.000"} for row in layout.rows
        ]
        assert [row.find_number for row in plain.rows] == ["7", "120-1", "12A"]
        assert [(row.sheet_qty, row.total_qty) for row in plain.rows] == [(6, 12), (9, 18), (3, 6)]
        assert plain.warnings == layout.warnings == []

    def test_layout_mode_is_what_reads_a_pdf_drawn_cell_by_cell(self):
        """Plain extraction of a cell-by-cell PDF puts every cell on its own line, so it yields no
        rows; layout extraction keeps a row on one line. This is why ``read_nest_report`` asks the
        child for layout text -- dropping the flag would silently empty every parts table."""
        content = nest_pdf()
        plain = parse_nest_report_text(_child_pages(content, layout=False))
        layout = parse_nest_report_text(_child_pages(content, layout=True))
        assert plain.rows == []
        assert [row.find_number for row in layout.rows] == ["7", "120-1", "12A"]
        assert [(row.sheet_qty, row.total_qty) for row in layout.rows] == [(6, 12), (9, 18), (3, 6)]
        assert (layout.job, layout.cnc_number, layout.runs) == (JOB, CNC, 3)

    def test_the_layout_flag_reaches_the_child_and_the_default_does_not(self):
        assert pdf_text_reader._parse_args(self._argv()).layout is False
        assert pdf_text_reader._parse_args([*self._argv(), "--layout"]).layout is True
        limits = PdfReadLimits(
            max_bytes=10, max_pages=1, max_page_chars=1, max_total_chars=1, cpu_seconds=1, wall_seconds=1.0
        )
        assert "--layout" not in pdf_text_reader._child_command(limits)

    @staticmethod
    def _argv():
        names = (
            "max-bytes",
            "max-pages",
            "max-page-chars",
            "max-total-chars",
            "cpu-seconds",
            "memory-bytes",
            "max-output-bytes",
        )
        argv = []
        for name in names:
            argv += [f"--{name}", "1"]
        return argv

    def test_read_nest_report_asks_for_layout_text(self, monkeypatch):
        seen = {}

        def fake(content, limits, *, layout=False):
            seen["layout"] = layout
            return pdf_text_reader.PdfReadResult(
                pages=[page(plain_row(1, "TEST-A_ITEM 7_ZZ"))], page_count=1, warnings=["w1"]
            )

        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", fake)
        parse = read_nest_report(b"%PDF-")
        assert seen == {"layout": True}
        assert [row.find_number for row in parse.rows] == ["7"] and "w1" in parse.warnings

    def test_a_synthetic_pdf_reads_end_to_end_through_the_child(self):
        parse = read_nest_report(nest_pdf())
        assert parse.text_found and parse.table_found
        assert [row.find_number for row in parse.rows] == ["7", "120-1", "12A"]
        assert parse.rows[0].flags == (FLAG_DASH,)

    @pytest.mark.parametrize("reason", ["timeout", "too_complex", "unreadable", "unavailable"])
    def test_a_reader_error_is_a_warning(self, monkeypatch, reason):
        def fake(content, limits, *, layout=False):
            raise PdfReadError(f"simulated {reason}", reason=reason)

        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", fake)
        parse = read_nest_report(b"%PDF-")
        assert parse.rows == [] and parse.warnings == [f"The parts table was not read: simulated {reason}"]

    def test_too_large_is_refused_before_any_child_runs_and_is_a_warning(self, monkeypatch):
        limits = PdfReadLimits(
            max_bytes=16, max_pages=1, max_page_chars=10, max_total_chars=10, cpu_seconds=1, wall_seconds=1.0
        )
        monkeypatch.setattr(table, "_reader_limits", lambda: limits)

        def no_child(*args, **kwargs):  # pragma: no cover - reaching this is the failure
            raise AssertionError("a too-large PDF must never reach the child process")

        monkeypatch.setattr(pdf_text_reader.subprocess, "Popen", no_child)
        monkeypatch.setattr(pdf_text_reader.subprocess, "run", no_child)
        parse = read_nest_report(b"%PDF-" + b"0" * 64)
        assert parse.rows == [] and len(parse.warnings) == 1
        assert parse.warnings[0].startswith("The parts table was not read:")

    def test_an_unexpected_reader_crash_is_a_warning(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("simulated crash")

        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", boom)
        parse = read_nest_report(b"%PDF-")
        assert parse.warnings == ["The parts table was not read: the PDF reader failed."]

    def test_a_missing_file_is_a_warning(self, tmp_path):
        parse = read_nest_report_file(str(tmp_path / "absent.pdf"))
        assert parse.rows == [] and "could not be opened" in parse.warnings[0]
