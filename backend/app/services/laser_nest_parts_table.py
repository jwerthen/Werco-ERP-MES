"""Read the parts table of a laser nest report PDF -- deterministically, never by AI.

A nest report prints a header block and a parts table::

    Job      <unit drawing #>-<job suffix>
    Ref      <code>                      Quantity   <runs>
    CNC      <cnc #>   <X> x <Y> x <thickness>   <date>
    ...
    #  Reference                      Sheet  Total  Missing  Weight  Dimensions
    1  TEST-A_ITEM -7_ZZ BRACKET      6      12     0        1.25    4.000 x 2.000

What the columns mean (verified on real reports; the plan's first reading was wrong):

* ``#`` is the balloon label drawn on the nest picture -- NOT a find number.
* ``Reference`` is a DXF file name, cut at 40 characters. The find number is read from its
  ``ITEM <n>`` token; a leading dash (``ITEM -7``) is separator noise, dropped and flagged.
* ``Sheet`` is the pieces THIS program makes across all its ``Quantity`` runs -- not per sheet.
  Per sheet = Sheet / Quantity, and only when that divides exactly.
* ``Total`` is the whole JOB's pieces of that part, repeated on every nest that cuts it. Never
  sum it across nests.
* ``Missing`` is pieces the program could not place.

This module is PURE: text in, a :class:`NestReportParse` out. No database, no file I/O, no LLM.
:func:`read_nest_report` is the one I/O wrapper, and it reads the PDF ONLY through the bounded
child process (``pdf_text_reader.read_pdf_pages`` with ``layout=True``), never with in-process
pypdf: the upload is untrusted. Layout mode keeps each header label on its value's line; the row
parser also accepts plain-mode rows (``... 4.000 2.000x``), so a plain read still yields rows.

It never guesses. Anything it cannot read becomes a plain-language warning or a row flag, and a
row whose find number is missing, doubled or possibly truncated carries ``find_number=None`` (or a
``maybe_truncated`` flag) so the matcher never proposes a part for it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

from app.models.laser_nest_part import FIND_NUMBER_MAX, REFERENCE_MAX

# The nest software cuts the Reference cell at this width. A reference this long may be cut.
REFERENCE_PRINT_WIDTH = 40
# Hard caps: a real report has at most a dozen rows; anything near these is not a nest report.
MAX_ROWS = 200
MAX_WARNINGS = 25
# Lines longer than this are never handed to the row regex (bounds its backtracking).
MAX_LINE_CHARS = 400
QUOTE_CHARS = 80

# Row flags (plain strings, stored on ``laser_nest_parts.find_flags``).
FLAG_DASH = "dash_prefixed"
FLAG_TRUNCATED = "maybe_truncated"
FLAG_AMBIGUOUS = "ambiguous"
FLAG_NO_FIND = "no_find_number"
FLAG_REFERENCE_CUT = "reference_cut"

_HEADER_RE = re.compile(r"#\s+Reference\s+Sheet\s+Total\s+Missing\s+Weight\s+Dimensions", re.IGNORECASE)
# Right-anchored: a lazy reference followed by exactly six numeric fields. Accepts layout mode
# ("4.000  x  2.000") and plain mode ("4.000 2.000x").
_ROW_RE = re.compile(
    r"^\s*(\d{1,4})\s+(.+?)\s+(\d{1,7})\s+(\d{1,7})\s+(\d{1,7})\s+(\d{1,9}(?:\.\d+)?)"
    r"\s+(\d{1,9}(?:\.\d+)?)\s*x?\s*(\d{1,9}(?:\.\d+)?)\s*x?\s*$",
    re.IGNORECASE,
)
_JOB_RE = re.compile(r"^\s*Job\s+(\S{1,120})", re.IGNORECASE)
_QUANTITY_RE = re.compile(r"\bQuantity\s+(\d{1,6})\b", re.IGNORECASE)
_CNC_RE = re.compile(
    r"^\s*CNC\s+(\S{1,100})\s+(\d{1,6}(?:\.\d+)?)\s*x\s*(\d{1,6}(?:\.\d+)?)\s*x\s*(\d{1,4}(?:\.\d+)?)",
    re.IGNORECASE,
)
# The find token. The lookahead stops "ITEM 12AB" from matching "12A" (or "12").
_FIND_RE = re.compile(r"ITEM\s*(-?)\s*(\d+(?:-\d+|[A-Za-z])?)(?=[\s_]|$)", re.IGNORECASE)
_STATED_QTY_RE = re.compile(r"QTY\s*(\d{1,5})\s*PER\s*U", re.IGNORECASE)


@dataclass(frozen=True)
class NestPartRow:
    """One parsed parts-table row. Quantities are the printed integers; weight / dims stay strings."""

    row_index: int  # 1-based order in the table (stable across re-parses of the same PDF)
    label_no: int  # the printed "#" -- a picture balloon, not a find number
    reference_raw: str
    find_number: Optional[str]
    flags: tuple[str, ...]
    description: Optional[str]
    stated_qty_per_unit: Optional[int]
    sheet_qty: int
    total_qty: int
    missing_qty: int
    weight_raw: str
    dim_x_raw: str
    dim_y_raw: str
    qty_per_run: Optional[int]

    @property
    def proposable(self) -> bool:
        """False when the find number must never be matched automatically."""
        return self.find_number is not None and FLAG_TRUNCATED not in self.flags

    def as_dict(self) -> dict:
        return {
            "row_index": self.row_index,
            "label_no": self.label_no,
            "reference_raw": self.reference_raw,
            "find_number": self.find_number,
            "flags": list(self.flags),
            "description": self.description,
            "stated_qty_per_unit": self.stated_qty_per_unit,
            "sheet_qty": self.sheet_qty,
            "total_qty": self.total_qty,
            "missing_qty": self.missing_qty,
            "weight_raw": self.weight_raw,
            "dim_x_raw": self.dim_x_raw,
            "dim_y_raw": self.dim_y_raw,
            "qty_per_run": self.qty_per_run,
        }


@dataclass
class NestReportParse:
    """What the text layer said. ``text_found`` False means there was nothing to read (scanned PDF)."""

    text_found: bool = False
    table_found: bool = False
    job: Optional[str] = None
    cnc_number: Optional[str] = None
    runs: Optional[int] = None
    sheet_x: Optional[str] = None
    sheet_y: Optional[str] = None
    thickness: Optional[str] = None
    rows: List[NestPartRow] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def warn(self, message: str) -> None:
        if len(self.warnings) < MAX_WARNINGS and message not in self.warnings:
            self.warnings.append(message)

    def as_dict(self) -> dict:
        return {
            "text_found": self.text_found,
            "table_found": self.table_found,
            "job": self.job,
            "cnc_number": self.cnc_number,
            "runs": self.runs,
            "sheet_x": self.sheet_x,
            "sheet_y": self.sheet_y,
            "thickness": self.thickness,
            "rows": [row.as_dict() for row in self.rows],
            "warnings": list(self.warnings),
        }


def _quote(line: str) -> str:
    text = " ".join(line.split())
    return text if len(text) <= QUOTE_CHARS else text[: QUOTE_CHARS - 1] + "…"


def parse_find_number(reference: str) -> tuple[Optional[str], tuple[str, ...]]:
    """The find number in a Reference cell, plus its flags. Never guesses.

    * no ``ITEM`` token -> ``(None, (no_find_number,))``;
    * two or more -> ``(None, (ambiguous,))``;
    * ``ITEM -7`` -> ``("7", (dash_prefixed,))``;
    * a reference at the print width whose find token runs to its end -> the number plus
      ``maybe_truncated`` (``ITEM 12`` cut to ``ITEM 1`` still reads "1", so it must never be
      matched automatically).
    """
    matches = list(_FIND_RE.finditer(reference))
    if not matches:
        return None, (FLAG_NO_FIND,)
    if len(matches) > 1:
        return None, (FLAG_AMBIGUOUS,)
    match = matches[0]
    flags: list[str] = []
    if match.group(1):
        flags.append(FLAG_DASH)
    number = match.group(2).upper()
    if len(number) > FIND_NUMBER_MAX:
        return None, (*flags, FLAG_NO_FIND)
    if len(reference) >= REFERENCE_PRINT_WIDTH and match.end() >= len(reference.rstrip()):
        flags.append(FLAG_TRUNCATED)
    return number, tuple(flags)


def _description(reference: str) -> Optional[str]:
    match = _FIND_RE.search(reference)
    if match is None:
        return None
    text = reference[match.end() :].strip(" _")
    return text or None


def _stated_qty(reference: str) -> Optional[int]:
    match = _STATED_QTY_RE.search(reference)
    return int(match.group(1)) if match else None


def _parse_header(lines: Sequence[str], parse: NestReportParse) -> None:
    for line in lines:
        if len(line) > MAX_LINE_CHARS:
            continue
        if parse.job is None:
            job = _JOB_RE.match(line)
            if job:
                parse.job = job.group(1)
        if parse.runs is None:
            quantity = _QUANTITY_RE.search(line)
            if quantity:
                parse.runs = int(quantity.group(1))
        if parse.cnc_number is None:
            cnc = _CNC_RE.match(line)
            if cnc:
                parse.cnc_number = cnc.group(1)
                parse.sheet_x, parse.sheet_y, parse.thickness = cnc.group(2), cnc.group(3), cnc.group(4)


def _row_from_match(match: re.Match, row_index: int, runs: Optional[int], parse: NestReportParse) -> NestPartRow:
    return row_from_fields(
        row_index=row_index,
        label_no=int(match.group(1)),
        reference=match.group(2),
        sheet=int(match.group(3)),
        total=int(match.group(4)),
        missing=int(match.group(5)),
        weight_raw=match.group(6),
        dim_x_raw=match.group(7),
        dim_y_raw=match.group(8),
        runs=runs,
        parse=parse,
    )


def row_from_fields(
    *,
    row_index: int,
    label_no: int,
    reference: str,
    sheet: int,
    total: int,
    missing: int,
    weight_raw: str,
    dim_x_raw: str,
    dim_y_raw: str,
    runs: Optional[int],
    parse: NestReportParse,
) -> NestPartRow:
    """One row from its printed fields: the text-layer parser and the AI fallback (6d) share it, so
    the find number, its flags and the per-run quantity are derived by the same rules whoever read
    the cells. Warnings land on ``parse``."""
    reference = reference.strip()
    flags: list[str] = []
    if len(reference) > REFERENCE_MAX:
        reference = reference[:REFERENCE_MAX]
        flags.append(FLAG_REFERENCE_CUT)
    find_number, find_flags = parse_find_number(reference)
    flags.extend(find_flags)
    if len(reference) >= REFERENCE_PRINT_WIDTH and FLAG_REFERENCE_CUT not in flags:
        flags.append(FLAG_REFERENCE_CUT)
    label = label_no
    qty_per_run = None
    if runs:
        if sheet % runs == 0:
            qty_per_run = sheet // runs
        else:
            parse.warn(f"Row {label}: {sheet} pieces do not divide evenly over {runs} runs.")
    if sheet > total:
        parse.warn(f"Row {label}: this program makes {sheet} pieces but the job total is {total}.")
    if missing > 0:
        parse.warn(f"Row {label}: {missing} pieces were not placed on the nest (Missing).")
    return NestPartRow(
        row_index=row_index,
        label_no=label,
        reference_raw=reference,
        find_number=find_number,
        flags=tuple(dict.fromkeys(flags)),
        description=_description(reference),
        stated_qty_per_unit=_stated_qty(reference),
        sheet_qty=sheet,
        total_qty=total,
        missing_qty=missing,
        weight_raw=weight_raw,
        dim_x_raw=dim_x_raw,
        dim_y_raw=dim_y_raw,
        qty_per_run=qty_per_run,
    )


def parse_nest_report_text(page_texts: Sequence[str]) -> NestReportParse:
    """Parse the text of a nest report (one string per page). Pure; never raises on content."""
    parse = NestReportParse()
    lines: list[str] = []
    for text in page_texts:
        lines.extend((text or "").splitlines())
    if not any(line.strip() for line in lines):
        parse.warn("The PDF has no text layer, so its parts table could not be read.")
        return parse
    parse.text_found = True
    _parse_header(lines, parse)

    in_table = False
    table_ended = False
    seen_header = 0
    for line in lines:
        if _HEADER_RE.search(line):
            seen_header += 1
            if seen_header > 1:
                parse.warn("The parts table header appears more than once; the rows after it were not verified.")
            in_table, table_ended = True, False
            continue
        if not in_table or table_ended or not line.strip():
            continue
        match = _ROW_RE.match(line) if len(line) <= MAX_LINE_CHARS else None
        if match is None:
            if parse.rows and seen_header == 1:
                table_ended = True  # the table ends at its first non-row line
            else:
                parse.warn(f'A line in the parts table could not be read: "{_quote(line)}".')
            continue
        if len(parse.rows) >= MAX_ROWS:
            parse.warn(f"The parts table has more than {MAX_ROWS} rows; only the first {MAX_ROWS} were read.")
            break
        parse.rows.append(_row_from_match(match, len(parse.rows) + 1, parse.runs, parse))

    parse.table_found = seen_header > 0
    if not parse.table_found:
        parse.warn("No parts table was found in the PDF.")
    elif not parse.rows:
        parse.warn("The parts table has no rows.")
    if parse.job is None:
        parse.warn("The Job line could not be read.")
    if parse.cnc_number is None:
        parse.warn("The CNC line could not be read.")
    if parse.runs is None:
        parse.warn("The Quantity (runs) could not be read.")
    return parse


# --------------------------------------------------------------------------- #
# I/O wrapper -- the bounded child process, never in-process pypdf
# --------------------------------------------------------------------------- #
def _reader_limits():
    from app.services.pdf_text_reader import PdfReadLimits

    # A nest report is one page of a few KB of text. Generous but bounded.
    return PdfReadLimits(
        max_bytes=25 * 1024 * 1024,
        max_pages=5,
        max_page_chars=60_000,
        max_total_chars=120_000,
        cpu_seconds=10,
        wall_seconds=20.0,
    )


def read_nest_report(content: bytes) -> NestReportParse:
    """Parse a nest report PDF's parts table. Never raises: a read failure is a warning."""
    from app.services.pdf_text_reader import PdfReadError, read_pdf_pages

    try:
        result = read_pdf_pages(content, _reader_limits(), layout=True)
    except PdfReadError as exc:
        parse = NestReportParse()
        parse.warn(f"The parts table was not read: {exc}")
        return parse
    except Exception:  # noqa: BLE001 - a parts table is never worth failing an import or preview for
        parse = NestReportParse()
        parse.warn("The parts table was not read: the PDF reader failed.")
        return parse
    parse = parse_nest_report_text(result.pages)
    for warning in result.warnings:
        parse.warn(warning)
    return parse


def read_nest_report_file(path: str) -> NestReportParse:
    """:func:`read_nest_report` over a file on disk (the import's package dir). Never raises."""
    try:
        with open(path, "rb") as handle:
            content = handle.read()
    except OSError:
        parse = NestReportParse()
        parse.warn("The parts table was not read: the PDF file could not be opened.")
        return parse
    return read_nest_report(content)
