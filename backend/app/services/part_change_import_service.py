"""Unit change log workbook import (PR 4d): read the retired per-unit Excel workbook into the change log.

Three layers, each usable on its own:

1. **The reader** (:func:`read_workbook`) is pure: bytes in, per-sheet rows out, no database. It
   reads BY POSITION -- columns A-R are fixed, and the header row repeats ``INITIALS`` four times,
   which ``import_service``'s duplicate-header guard would refuse -- and only CHECKS the labels: a
   sheet whose labels are not where they belong is refused, never re-mapped. Resource caps run
   before openpyxl sees the file (:func:`check_xlsx_archive`), and ``defusedxml`` (a runtime
   dependency) hardens openpyxl's own XML parsing.
2. **The planner** (:func:`plan_sheet`) reads the database and says, per sheet, what a commit
   would write: the unit part and BOM lines through PR 4b's Unit Setup planner
   (``bom_import_service.plan_unit_setup``), and one change-log entry per change-text group. It
   writes nothing. Its ``plan_hash`` covers every value a commit would write, including the users
   the initials map resolves to.
3. **The commit** (:func:`commit_import`) re-plans the selected sheets under locks, refuses 409 on
   any error or any changed hash, and writes -- PR 4b's ``apply_unit_setup(commit=False)`` only when
   a find number is missing from the unit's BOM, then ``part_change_service.record_imported_entry``
   (the change log's one writer) per new entry -- and writes every audit row LAST (the audit-chain
   lock is global). It never commits: the router does, inside ``required_audit``.

Re-running is safe. Every entry carries ``import_source_ref = ucl1|{drawing}|{find}|{group}|{occ}``
-- no revision and no row number, so a sheet renamed after a revision bump, or a row inserted above,
never re-imports -- and ``uq_part_change_entries_company_import_ref`` is the backstop. An entry
already typed into the app (same part, find number, kind, text and date) is skipped as
"already recorded". A re-run writes nothing, not even an audit row.

Owner decisions (2026-12-10): only Admin and Manager import (the routes; the import creates parts);
cell comments are flagged in the preview, never imported; MATL THK / MATL TYPE are not stored
(``parts`` has no material column); the importer never bumps a revision and never rebinds a part.
"""

from __future__ import annotations

import hashlib
import io
import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from defusedxml import ElementTree as SafeElementTree
from fastapi import HTTPException
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from sqlalchemy.orm import Session

from app.db.locks import acquire_generator_lock
from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem, live_active_bom_first
from app.models.part import Part
from app.models.part_change import (
    KIND_ENGINEERING_CHANGE,
    KIND_FLOOR_SUGGESTION,
    STATUS_APPROVED,
    STATUS_IMPLEMENTED,
    STATUS_OPEN,
    STATUS_RECORDED,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    STATUS_UNDER_REVIEW,
    STATUS_VERIFIED,
    STATUS_WITHDRAWN,
    PartChangeEntry,
    entry_label,
)
from app.models.user import User
from app.schemas.bom_import import BOMImportAssembly, BOMImportCommitRequest, BOMImportItem
from app.schemas.part_change_import import (
    ChangeLogImportEntry,
    ChangeLogImportFlag,
    ChangeLogImportInitials,
    ChangeLogImportIssue,
    ChangeLogImportLine,
    ChangeLogImportReminder,
    ChangeLogImportResponse,
    ChangeLogImportSheet,
)
from app.services import bom_import_service
from app.services import part_change_service as change_log
from app.services.audit_service import AuditService
from app.services.bom_line_sourcing import splice_prefix
from app.services.company_time import company_today
from app.services.import_service import MAX_IMPORT_FILE_BYTES, ImportFileError
from app.services.part_customer_link_service import apply_customer_link
from app.services.part_revision_service import normalize_revision_label

# --------------------------------------------------------------------------- limits

MAX_ZIP_ENTRIES = 200
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
# The ratio cap applies only to an entry that expands past this: a small part (styles, a sheet of blank
# formatted cells) can legitimately compress past 100:1, and the total cap already bounds the rest.
COMPRESSION_RATIO_FLOOR_BYTES = 1024 * 1024
MAX_SHEETS = 20
MAX_COLUMNS = 18  # A-R
MAX_DATA_ROWS = 2000
HEADER_SEARCH_FIRST_ROW = 4
HEADER_SEARCH_LAST_ROW = 10
INITIALS_MAX_LENGTH = 20
FIND_NUMBER_MAX_LENGTH = 20
EARLIEST_EXPECTED_DATE = date(2020, 1, 1)
MAX_COMMENT_CHARS = 500

REF_PREFIX = "ucl1"
GROUP_ENG = "eng"
GROUP_SUG = "sug"
WHOLE_UNIT = "UNIT"
LOCK_NAMESPACE = "part_change_import"
AUDIT_SOURCE = "change_log_import"
IMPORT_RESOURCE_TYPE = "part_change_log_import"
REQUIRED_AUDIT_DETAIL = "The audit record for the change-log import could not be saved; nothing was imported. Retry."

COLUMNS = "ABCDEFGHIJKLMNOPQR"
TITLE = "unit change log"
ITEM_NUMBER = re.compile(r"^\d+(-?[A-Za-z0-9]+)?$")
SUB_ITEM = re.compile(r"^\d+(-[A-Za-z0-9]+|[A-Za-z]+)$")
REMINDER = re.compile(r"log it|something (was )?changed", re.IGNORECASE)
REVISION_PREFIX = re.compile(r"^rev\.?\s*", re.IGNORECASE)
REVISION_SUFFIX = re.compile(r"^(?P<drawing>.*?)\s+rev\.?\s*(?P<revision>\S+)\s*$", re.IGNORECASE)
US_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})$")
DIMENSIONS = re.compile(r"(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)")

SPLICED = "SPLICED"
OUTSOURCED = "OUTSOURCED"
E_VALUES = {
    "": (False, False),
    "spliced": (True, False),
    "outsourced": (False, True),
    "spliced/outsourced": (True, True),
}
STATUS_WORDS = {
    "open": STATUS_OPEN,
    "under review": STATUS_UNDER_REVIEW,
    "approved": STATUS_APPROVED,
    "rejected": STATUS_REJECTED,
    "implemented": STATUS_IMPLEMENTED,
}
CONTENT_MATCH_HIDDEN_STATUSES = frozenset({STATUS_WITHDRAWN, STATUS_SUPERSEDED})
RESPONSE_DECISIONS = frozenset({STATUS_UNDER_REVIEW, STATUS_APPROVED, STATUS_REJECTED})

_MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_DOC_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _norm(value: Any) -> str:
    """Case-folded text with every run of whitespace (newlines included) collapsed to one space."""
    return " ".join(str(value or "").split()).casefold()


def _text(value: Any) -> Optional[str]:
    """A cell as stripped text; whitespace-only and empty cells are blank (``None``)."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def _key(text: Optional[str]) -> str:
    """Comparison form of an entry's text: whitespace collapsed, case folded."""
    return _norm(text)


def source_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# --------------------------------------------------------------------------- archive caps


def check_xlsx_archive(content: bytes) -> None:
    """Refuse (``ImportFileError`` -> 400) a file that is not a bounded .xlsx, BEFORE openpyxl opens it.

    Size (the shared ``MAX_IMPORT_FILE_BYTES``), entry count, total declared uncompressed size and
    each entry's compression ratio: the zip-bomb shapes. A declared size cannot be exceeded at read
    time (``zipfile`` stops at it), so the declared sizes are the bound.
    """
    if not content:
        raise ImportFileError("The file is empty.")
    if len(content) > MAX_IMPORT_FILE_BYTES:
        raise ImportFileError(f"The file is larger than {MAX_IMPORT_FILE_BYTES // (1024 * 1024)} MB.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ImportFileError("The file is not an Excel workbook (.xlsx).") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise ImportFileError(f"The workbook has more than {MAX_ZIP_ENTRIES} parts.")
        total = 0
        for entry in entries:
            total += entry.file_size
            ratio_exceeded = entry.file_size > MAX_COMPRESSION_RATIO * max(entry.compress_size, 1)
            if entry.file_size > COMPRESSION_RATIO_FLOOR_BYTES and ratio_exceeded:
                raise ImportFileError("The workbook is compressed beyond what a spreadsheet needs; it was not opened.")
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ImportFileError(f"The workbook expands past {MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB.")
        names = {entry.filename for entry in entries}
        if "xl/workbook.xml" not in names or "[Content_Types].xml" not in names:
            raise ImportFileError("The file is not an Excel workbook (.xlsx).")


def _zip_path(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, target))


def _relationships(archive: zipfile.ZipFile, path: str) -> List[Tuple[str, str, str]]:
    """``(id, type, target)`` for every relationship in ``path`` (missing -> empty)."""
    try:
        root = SafeElementTree.fromstring(archive.read(path))
    except KeyError:
        return []
    return [
        (rel.get("Id") or "", rel.get("Type") or "", rel.get("Target") or "")
        for rel in root.iter(f"{_REL_NS}Relationship")
    ]


def read_cell_comments(content: bytes) -> Dict[str, List[Tuple[str, str]]]:
    """``{sheet name: [(cell ref, comment text), ...]}`` read straight from the package.

    openpyxl's read-only mode carries no comments, and loading the whole workbook to get them
    would undo the read-only bound, so the comment parts are parsed directly (defusedxml).
    """
    found: Dict[str, List[Tuple[str, str]]] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        workbook = SafeElementTree.fromstring(archive.read("xl/workbook.xml"))
        targets = {rel_id: target for rel_id, _, target in _relationships(archive, "xl/_rels/workbook.xml.rels")}
        for sheet in workbook.iter(f"{_MAIN_NS}sheet"):
            target = targets.get(sheet.get(_DOC_REL_ID) or "")
            if not target:
                continue
            sheet_path = _zip_path("xl", target)
            rels_path = posixpath.join(posixpath.dirname(sheet_path), "_rels", posixpath.basename(sheet_path) + ".rels")
            for _, rel_type, rel_target in _relationships(archive, rels_path):
                if not rel_type.endswith("/comments"):
                    continue
                try:
                    comments = SafeElementTree.fromstring(
                        archive.read(_zip_path(posixpath.dirname(sheet_path), rel_target))
                    )
                except KeyError:
                    continue
                for comment in comments.iter(f"{_MAIN_NS}comment"):
                    text = "".join(node.text or "" for node in comment.iter(f"{_MAIN_NS}t")).strip()
                    if text:
                        found.setdefault(sheet.get("name") or "", []).append(
                            (comment.get("ref") or "", text[:MAX_COMMENT_CHARS])
                        )
    return found


# --------------------------------------------------------------------------- reader (pure)


@dataclass
class Issue:
    message: str
    row: Optional[int] = None
    column: Optional[str] = None


@dataclass
class TextGroup:
    """A change-text group (ENG: G/H/I, SUG: L/M/N) and its add-ons (VER: J/K, RESP: O/P/Q/R)."""

    text: str
    on: Optional[date]
    initials: Optional[str]
    # Content refusals (an unreadable / future date, over-long initials). Reported only when the
    # group would be WRITTEN: a group already in the ERP is not re-judged.
    errors: List[Issue] = field(default_factory=list)
    warnings: List[Issue] = field(default_factory=list)
    status: Optional[str] = None  # SUG only (column O)
    verified_on: Optional[date] = None  # ENG only (J)
    verified_initials: Optional[str] = None  # ENG only (K)
    response_text: Optional[str] = None  # SUG only (P)
    response_on: Optional[date] = None  # SUG only (Q)
    response_initials: Optional[str] = None  # SUG only (R)


@dataclass
class SheetRow:
    row: int
    find: Optional[str]  # None = a whole-unit row (item # UNIT)
    is_line: bool
    thickness: Optional[str] = None
    material: Optional[str] = None
    quantity: Optional[float] = None
    spliced: bool = False
    outsourced: bool = False
    name: Optional[str] = None
    eng: Optional[TextGroup] = None
    sug: Optional[TextGroup] = None

    @property
    def find_key(self) -> str:
        return self.find if self.find is not None else WHOLE_UNIT

    @property
    def hardware(self) -> bool:
        return _norm(self.thickness) == "hardware"

    @property
    def supplied(self) -> bool:
        return _norm(self.material) == "supplied"


@dataclass
class SheetRead:
    name: str
    drawing: Optional[str] = None
    revision: Optional[str] = None
    rows: List[SheetRow] = field(default_factory=list)
    reminders: List[ChangeLogImportReminder] = field(default_factory=list)
    flags: List[ChangeLogImportFlag] = field(default_factory=list)
    errors: List[Issue] = field(default_factory=list)
    warnings: List[Issue] = field(default_factory=list)


@dataclass
class WorkbookRead:
    sheets: List[SheetRead]
    skipped_sheets: List[str]


def _parse_date(value: Any, cell: str, row: int, column: str, today: date, group: TextGroup) -> Optional[date]:
    """A sheet date: a date / datetime, an Excel serial, or US text ``m/d/yy`` / ``m/d/yyyy``."""
    parsed: Optional[date] = None
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            converted = from_excel(value)
            parsed = converted.date() if isinstance(converted, datetime) else converted
        except (ValueError, OverflowError, TypeError):
            parsed = None
    elif isinstance(value, str):
        match = US_DATE.match(value.strip())
        if match:
            month, day, year = (int(part) for part in match.groups())
            if year < 100:
                year += 2000
            try:
                parsed = date(year, month, day)
            except ValueError:
                parsed = None
    if not isinstance(parsed, date):
        group.errors.append(Issue(f"{cell}: '{value}' is not a date (use m/d/yyyy).", row, column))
        return None
    if parsed > today:
        group.errors.append(Issue(f"{cell}: {parsed.isoformat()} is in the future.", row, column))
        return None
    if parsed < EARLIEST_EXPECTED_DATE:
        group.warnings.append(Issue(f"{cell}: {parsed.isoformat()} is before 2020; check it.", row, column))
    return parsed


def _initials(value: Any, cell: str, row: int, column: str, group: TextGroup) -> Optional[str]:
    text = _text(value)
    if text is not None and len(text) > INITIALS_MAX_LENGTH:
        group.errors.append(Issue(f"{cell}: initials are longer than {INITIALS_MAX_LENGTH} characters.", row, column))
    return text


def _parse_find(value: Any, row: int, sheet: SheetRead) -> Tuple[Optional[str], bool]:
    """``(find number, ok)``; a whole-unit row is ``(None, True)``."""
    if isinstance(value, bool):
        sheet.errors.append(Issue(f"A{row}: '{value}' is not an item number.", row, "A"))
        return None, False
    if isinstance(value, int):
        return str(value), True
    if isinstance(value, float):
        if value.is_integer():
            sheet.flags.append(
                ChangeLogImportFlag(
                    kind="float_item_number",
                    row=row,
                    cell=f"A{row}",
                    message=f"A{row}: item number {value!r} was read as {int(value)}.",
                )
            )
            return str(int(value)), True
        sheet.errors.append(Issue(f"A{row}: '{value}' is not an item number.", row, "A"))
        return None, False
    text = str(value).strip()
    if text.upper() == WHOLE_UNIT:
        return None, True
    if not ITEM_NUMBER.match(text) or len(text) > FIND_NUMBER_MAX_LENGTH:
        sheet.errors.append(Issue(f"A{row}: '{text}' is not an item number (e.g. 12, 12-3, 12a).", row, "A"))
        return None, False
    return text, True


def _text_group(
    cells: Sequence[Any],
    row: int,
    text_col: str,
    date_col: str,
    initials_col: str,
    today: date,
    sheet: SheetRead,
    find: Optional[str],
) -> Optional[TextGroup]:
    text = _text(cells[COLUMNS.index(text_col)])
    raw_date = cells[COLUMNS.index(date_col)]
    raw_date = raw_date if _text(raw_date) is not None else None
    raw_initials = _text(cells[COLUMNS.index(initials_col)])
    if text is None and raw_date is None and raw_initials is None:
        return None
    if text is not None and raw_date is None and raw_initials is None and REMINDER.search(text):
        sheet.reminders.append(ChangeLogImportReminder(row=row, find_number=find, column=text_col, text=text))
        return None
    if text is None:
        sheet.errors.append(
            Issue(f"Row {row}: {date_col}/{initials_col} are filled but {text_col} (the text) is blank.", row, text_col)
        )
        return None
    missing = [col for col, value in ((date_col, raw_date), (initials_col, raw_initials)) if value is None]
    if missing:
        sheet.errors.append(
            Issue(f"Row {row}: {text_col} has text but {' and '.join(missing)} is blank.", row, missing[0])
        )
        return None
    group = TextGroup(text=text, on=None, initials=None)
    group.on = _parse_date(raw_date, f"{date_col}{row}", row, date_col, today, group)
    group.initials = _initials(raw_initials, f"{initials_col}{row}", row, initials_col, group)
    return group


def _read_row(cells: Sequence[Any], row: int, today: date, sheet: SheetRead) -> Optional[SheetRow]:
    find, ok = _parse_find(cells[0], row, sheet)
    if not ok:
        return None
    b, c, d, e, f = (_text(cells[i]) for i in range(1, 6))
    line = SheetRow(row=row, find=find, is_line=any(v is not None for v in (b, c, d, e, f)))
    if line.is_line:
        if find is None:
            sheet.errors.append(Issue(f"Row {row}: a UNIT row carries no item details (B-F).", row, "B"))
            return None
        spliced_outsourced = E_VALUES.get((e or "").replace(" ", "").casefold())
        if spliced_outsourced is None:
            sheet.errors.append(Issue(f"E{row}: '{e}' is not SPLICED, OUTSOURCED or SPLICED / OUTSOURCED.", row, "E"))
            return None
        line.spliced, line.outsourced = spliced_outsourced
        quantity = cells[3]
        if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or not quantity > 0:
            sheet.errors.append(Issue(f"D{row}: the quantity per unit must be a number above 0.", row, "D"))
            return None
        if f is None:
            sheet.errors.append(Issue(f"F{row}: the part name is blank.", row, "F"))
            return None
        line.thickness, line.material, line.quantity, line.name = b, c, float(quantity), f

    line.eng = _text_group(cells, row, "G", "H", "I", today, sheet, find)
    line.sug = _text_group(cells, row, "L", "M", "N", today, sheet, find)

    verified_date = cells[COLUMNS.index("J")]
    verified_date = verified_date if _text(verified_date) is not None else None
    verified_initials = _text(cells[COLUMNS.index("K")])
    if verified_date is not None or verified_initials is not None:
        if verified_date is None or verified_initials is None:
            sheet.errors.append(Issue(f"Row {row}: a verification needs both J (date) and K (initials).", row, "J"))
        elif line.eng is None:
            sheet.errors.append(Issue(f"Row {row}: J/K verify a change, but G (the change) is blank.", row, "J"))
        else:
            line.eng.verified_on = _parse_date(verified_date, f"J{row}", row, "J", today, line.eng)
            line.eng.verified_initials = _initials(verified_initials, f"K{row}", row, "K", line.eng)

    status_text = _text(cells[COLUMNS.index("O")])
    response_text = _text(cells[COLUMNS.index("P")])
    response_date = cells[COLUMNS.index("Q")]
    response_date = response_date if _text(response_date) is not None else None
    response_initials = _text(cells[COLUMNS.index("R")])
    if line.sug is None:
        if any(v is not None for v in (status_text, response_text, response_date, response_initials)):
            sheet.errors.append(
                Issue(f"Row {row}: O-R answer a floor suggestion, but L (the suggestion) is blank.", row, "O")
            )
        return line
    if status_text is None:
        line.sug.status = STATUS_OPEN
        sheet.flags.append(
            ChangeLogImportFlag(
                kind="blank_status", row=row, cell=f"O{row}", message=f"O{row}: no status; imported as Open."
            )
        )
    else:
        status = STATUS_WORDS.get(_norm(status_text))
        if status is None:
            sheet.errors.append(
                Issue(
                    f"O{row}: '{status_text}' is not Open, Under Review, Approved, Rejected or Implemented.", row, "O"
                )
            )
            return line
        if status == STATUS_IMPLEMENTED and line.eng is None:
            # Judged only if the suggestion would be written: one already in the ERP may name a
            # change on another item, which an export cannot put on the same row.
            line.sug.errors.append(
                Issue(f"O{row}: Implemented needs the change that implemented it in G on the same row.", row, "O")
            )
        line.sug.status = status
    if any(v is not None for v in (response_text, response_date, response_initials)):
        if response_text is None:
            sheet.errors.append(Issue(f"Row {row}: Q/R are filled but P (the response) is blank.", row, "P"))
        elif response_date is None or response_initials is None:
            missing = [col for col, v in (("Q", response_date), ("R", response_initials)) if v is None]
            sheet.errors.append(
                Issue(f"Row {row}: P has a response but {' and '.join(missing)} is blank.", row, missing[0])
            )
        else:
            line.sug.response_text = response_text
            line.sug.response_on = _parse_date(response_date, f"Q{row}", row, "Q", today, line.sug)
            line.sug.response_initials = _initials(response_initials, f"R{row}", row, "R", line.sug)
    return line


def _header_from(value: Any) -> Tuple[Optional[str], Optional[str]]:
    """``(drawing, revision)`` out of ``"<drawing>  Rev. N"`` (A4, or the sheet name)."""
    text = _text(value)
    if text is None:
        return None, None
    match = REVISION_SUFFIX.match(text)
    if not match:
        return text, None
    return match.group("drawing").strip() or None, match.group("revision")


def _revision_label(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    try:
        return normalize_revision_label(REVISION_PREFIX.sub("", raw.strip()))
    except HTTPException:
        return None


def _check_labels(rows: List[Tuple[Any, ...]], header_row: int, sheet: SheetRead) -> bool:
    labels = [_norm(value) for value in rows[header_row - 1]]
    groups = [_norm(value) for value in rows[header_row - 2]] if header_row >= 2 else [""] * MAX_COLUMNS

    def at(column: str, source: List[str]) -> str:
        return source[COLUMNS.index(column)]

    checks = [
        ("A", at("A", labels) == "item #", "ITEM #"),
        ("E", at("E", labels).replace(" ", "") in {"spliced", "spliced/outsourced"}, "SPLICED / OUTSOURCED"),
        ("F", at("F", labels).startswith("part name"), "PART NAME / DESCRIPTION"),
        ("H", "date" in at("H", labels), "DATE OF CHANGE"),
        ("I", at("I", labels) == "initials", "INITIALS"),
        ("J", "verified" in at("J", labels), "DATE VERIFIED"),
        ("K", at("K", labels) == "initials", "INITIALS"),
        ("M", "note" in at("M", labels), "DATE OF NOTE"),
        ("N", at("N", labels) == "initials", "INITIALS"),
        ("O", at("O", labels) == "status", "STATUS"),
        ("Q", "date" in at("Q", labels), "DATE OF RESPONSE"),
        ("R", at("R", labels) == "initials", "INITIALS"),
        ("G", "engineering" in at("G", groups), "ENGINEERING CHANGES (row above)"),
        ("J", "verified" in at("J", groups), "PRODUCTION VERIFIED (row above)"),
        ("L", "suggestion" in at("L", groups), "PRODUCTION FLOOR SUGGESTIONS (row above)"),
        ("O", "response" in at("O", groups), "ENGINEERING RESPONSE (row above)"),
    ]
    wrong = [f"{column} should read {label}" for column, ok, label in checks if not ok]
    if wrong:
        sheet.errors.append(
            Issue(
                "The column headings are not the unit change log's, so the sheet was not read: " + "; ".join(wrong),
                header_row,
            )
        )
        return False
    return True


def _splice_flags(sheet: SheetRead) -> None:
    """Two or more splice siblings whose part name gives the same "a x b" size (shown, never fixed)."""
    groups: Dict[str, List[SheetRow]] = {}
    for line in sheet.rows:
        if line.is_line and line.spliced and line.find:
            prefix = splice_prefix(line.find)
            if prefix:
                groups.setdefault(prefix, []).append(line)
    for prefix, members in groups.items():
        by_size: Dict[Tuple[str, str], List[str]] = {}
        for member in members:
            match = DIMENSIONS.search(member.name or "")
            if match:
                by_size.setdefault((match.group(1), match.group(2)), []).append(member.find or "")
        for (a, b), finds in by_size.items():
            if len(finds) >= 2:
                sheet.flags.append(
                    ChangeLogImportFlag(
                        kind="splice_same_size",
                        message=f"Splice group {prefix}: items {', '.join(finds)} all read {a} x {b}. Check the pieces.",
                    )
                )


def _read_sheet(worksheet: Any, comments: List[Tuple[str, str]], today: date) -> SheetRead:
    sheet = SheetRead(name=worksheet.title)
    rows: List[Tuple[Any, ...]] = []
    for cells in worksheet.iter_rows(
        min_row=1, max_row=HEADER_SEARCH_LAST_ROW + MAX_DATA_ROWS + 1, max_col=MAX_COLUMNS, values_only=True
    ):
        rows.append(tuple(cells) + (None,) * (MAX_COLUMNS - len(cells)))
    while len(rows) < HEADER_SEARCH_LAST_ROW:
        rows.append((None,) * MAX_COLUMNS)

    if _norm(rows[0][0]) != TITLE:
        sheet.errors.append(Issue("A1 does not read UNIT CHANGE LOG; this is not a unit change log sheet.", 1, "A"))
        return sheet

    c2 = _text(rows[1][2])
    a4_drawing, a4_revision = _header_from(rows[3][0])
    name_drawing, name_revision = _header_from(sheet.name)
    sheet.drawing = c2 or a4_drawing or name_drawing
    if sheet.drawing is None:
        sheet.errors.append(Issue("C2 (the drawing number) is blank.", 2, "C"))
        return sheet
    for where, other in (("A4", a4_drawing), ("the sheet name", name_drawing)):
        if other and _norm(other) != _norm(sheet.drawing):
            sheet.flags.append(
                ChangeLogImportFlag(
                    kind="drawing_mismatch",
                    message=f"{where} names drawing '{other}', C2 names '{sheet.drawing}'; C2 was used.",
                )
            )
    c3 = _text(rows[2][2])
    raw_revision = c3 or a4_revision or name_revision
    sheet.revision = _revision_label(raw_revision)
    if sheet.revision is None:
        sheet.errors.append(
            Issue(f"C3 revision '{raw_revision or ''}' is not a revision label (e.g. Rev. 0 or Rev. B).", 3, "C")
        )
        return sheet
    if c3 is None:
        sheet.warnings.append(Issue(f"C3 (the revision) is blank; Rev. {sheet.revision} was read from A4/the name."))
    for where, other in (("A4", a4_revision), ("the sheet name", name_revision)):
        label = _revision_label(other)
        if other and label != sheet.revision:
            sheet.flags.append(
                ChangeLogImportFlag(
                    kind="revision_mismatch",
                    message=f"{where} says Rev. {other}, C3 says Rev. {sheet.revision}; C3 was used.",
                )
            )

    header_row = next(
        (
            number
            for number in range(HEADER_SEARCH_FIRST_ROW, HEADER_SEARCH_LAST_ROW + 1)
            if number <= len(rows) and _norm(rows[number - 1][0]) == "item #"
        ),
        None,
    )
    if header_row is None:
        sheet.errors.append(Issue("No ITEM # header row in rows 4-10."))
        return sheet
    if not _check_labels(rows, header_row, sheet):
        return sheet

    lines_seen: Dict[str, int] = {}
    data = rows[header_row:]
    for offset, cells in enumerate(data):
        number = header_row + 1 + offset
        if all(_text(value) is None for value in cells):
            break
        if offset >= MAX_DATA_ROWS:
            sheet.errors.append(Issue(f"The sheet has more than {MAX_DATA_ROWS} item rows.", number))
            return sheet
        if _text(cells[0]) is None:
            sheet.errors.append(Issue(f"Row {number}: A (item #) is blank but the row is not.", number, "A"))
            continue
        line = _read_row(cells, number, today, sheet)
        if line is None:
            continue
        if line.is_line and line.find is not None:
            folded = line.find.upper()
            if folded in lines_seen:
                sheet.errors.append(
                    Issue(
                        f"Item # {line.find} appears on rows {lines_seen[folded]} and {number}. A repeated item "
                        "row must leave B-F blank (a continuation row).",
                        number,
                        "A",
                    )
                )
                continue
            lines_seen[folded] = number
            if SUB_ITEM.match(line.find) and not line.spliced:
                sheet.flags.append(
                    ChangeLogImportFlag(
                        kind="sub_item_not_spliced",
                        row=number,
                        cell=f"E{number}",
                        message=f"Item {line.find} is a sub-item but E is not SPLICED; imported with no splice group.",
                    )
                )
        sheet.rows.append(line)

    for ref, text in comments:
        match = re.match(r"^([A-Z]+)(\d+)$", ref or "")
        if match and int(match.group(2)) > header_row:
            sheet.flags.append(
                ChangeLogImportFlag(
                    kind="cell_comment",
                    row=int(match.group(2)),
                    cell=ref,
                    message=f"Comment on {ref} (not imported): {text}",
                )
            )
    _splice_flags(sheet)
    return sheet


def read_workbook(content: bytes, *, today: date) -> WorkbookRead:
    """Read every visible sheet of a unit change log workbook. Pure; ``ImportFileError`` -> 400."""
    check_xlsx_archive(content)
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - any parser failure is "not a readable workbook"
        raise ImportFileError("The workbook could not be read.") from exc
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise ImportFileError(f"The workbook has more than {MAX_SHEETS} sheets.")
        try:
            comments = read_cell_comments(content)
        except Exception as exc:  # noqa: BLE001 - a malformed comments part is a malformed file
            raise ImportFileError("The workbook's comments could not be read.") from exc
        sheets: List[SheetRead] = []
        skipped: List[str] = []
        for worksheet in workbook.worksheets:
            if getattr(worksheet, "sheet_state", "visible") != "visible":
                skipped.append(worksheet.title)
                continue
            sheets.append(_read_sheet(worksheet, comments.get(worksheet.title, []), today))
    finally:
        workbook.close()
    return WorkbookRead(sheets=sheets, skipped_sheets=skipped)


# --------------------------------------------------------------------------- initials map


def parse_initials_map(raw: Optional[str]) -> Dict[str, Optional[int]]:
    """The ``initials_map`` form field: a JSON object ``{"xyz": 12, "abc": null}`` (422 otherwise)."""
    if raw is None or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="initials_map must be a JSON object") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="initials_map must be a JSON object")
    parsed: Dict[str, Optional[int]] = {}
    for key, user_id in value.items():
        initials = str(key).strip()
        if not initials or len(initials) > INITIALS_MAX_LENGTH:
            raise HTTPException(status_code=422, detail=f"initials_map key '{key}' is not 1-20 characters")
        if user_id is not None and (isinstance(user_id, bool) or not isinstance(user_id, int)):
            raise HTTPException(status_code=422, detail=f"initials_map['{key}'] must be a user id or null")
        folded = initials.casefold()
        if folded in parsed and parsed[folded] != user_id:
            raise HTTPException(status_code=422, detail=f"initials_map names '{initials}' twice")
        parsed[folded] = user_id
    return parsed


def resolve_initials_map(db: Session, company_id: int, mapping: Mapping[str, Optional[int]]) -> Dict[str, User]:
    """``{folded initials: user}``; 422 for any id that is not an active user of the active company."""
    ids = sorted({user_id for user_id in mapping.values() if user_id is not None})
    users = (
        {
            user.id: user
            for user in db.query(User)
            .filter(User.id.in_(ids), User.company_id == company_id, User.is_active == True)  # noqa: E712
            .all()
        }
        if ids
        else {}
    )
    unknown = [user_id for user_id in ids if user_id not in users]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"initials_map names user id(s) {', '.join(map(str, unknown))}, not active users of your company",
        )
    return {initials: users[user_id] for initials, user_id in mapping.items() if user_id is not None}


def _person(initials: Optional[str], users: Mapping[str, User]) -> change_log.ImportedPerson:
    user = users.get((initials or "").casefold()) if initials else None
    return change_log.ImportedPerson(
        user_id=user.id if user else None, name=user.full_name if user else None, initials=initials
    )


# --------------------------------------------------------------------------- planner


@dataclass
class PlannedEntry:
    row: SheetRow
    group: str
    group_data: TextGroup
    ref: str
    kind: str
    status: Optional[str]
    outcome: str
    existing: Optional[PartChangeEntry] = None


@dataclass
class SheetPlan:
    read: SheetRead
    sheet: ChangeLogImportSheet
    unit_part: Optional[Part] = None
    unit_payload: Optional[BOMImportCommitRequest] = None
    unit_plan: Any = None  # bom_import_service._UnitPlan, when the BOM is touched
    entries: List[PlannedEntry] = field(default_factory=list)


def _issue(sheet_name: str, issue: Issue) -> ChangeLogImportIssue:
    return ChangeLogImportIssue(sheet=sheet_name, row=issue.row, column=issue.column, message=issue.message)


def drawing_key(drawing: str) -> str:
    return " ".join(drawing.split()).upper()


def import_ref(drawing: str, find_key: str, group: str, occurrence: int) -> str:
    """``ucl1|{drawing}|{find}|{group}|{occ}`` -- no revision, no row number (module docstring)."""
    return f"{REF_PREFIX}|{drawing_key(drawing)}|{find_key.upper()}|{group}|{occurrence}"


def _unit_payload(read: SheetRead, customer_id: int) -> BOMImportCommitRequest:
    items = []
    for line in read.rows:
        if not line.is_line:
            continue
        splice = (splice_prefix(line.find) or line.find) if line.spliced else ""
        items.append(
            BOMImportItem(
                find_number=line.find,
                name=line.name,
                description=line.name,
                quantity=line.quantity,
                line_type="hardware" if line.hardware else None,
                sourcing="outsourced" if line.outsourced else None,
                customer_supplied=True if line.supplied else None,
                splice_group=splice,
            )
        )
    assert read.drawing is not None
    return BOMImportCommitRequest(
        assembly=BOMImportAssembly(
            part_number=read.drawing,
            drawing_number=read.drawing,
            name=read.drawing,
            revision=read.revision,
            customer_id=customer_id,
        ),
        items=items,
        unit_setup=True,
        number_components_from_drawing=True,
        reconcile_existing_draft=True,
    )


def _bom_lines(db: Session, company_id: int, bom: Optional[BOM]) -> Dict[str, BOMItem]:
    if bom is None:
        return {}
    rows = tenant_query(db, BOMItem, company_id).filter(BOMItem.bom_id == bom.id).all()
    return {(row.find_number or "").strip().upper(): row for row in rows if (row.find_number or "").strip()}


def _live_bom(db: Session, company_id: int, part_id: int) -> Optional[BOM]:
    # The active revision's BOM when a part holds several (migration 144).
    return (
        tenant_query(db, BOM, company_id)
        .filter(BOM.part_id == part_id, BOM.is_deleted == False)  # noqa: E712
        .order_by(*live_active_bom_first())
        .first()
    )


def plan_sheet(
    db: Session,
    company_id: int,
    read: SheetRead,
    *,
    customer_id: int,
    customer_name: Optional[str],
    users: Mapping[str, User],
    lock: bool,
    duplicate_drawings: Set[str],
) -> SheetPlan:
    """What a commit of ``read`` would write. READS ONLY (``lock`` takes row locks for the commit)."""
    out = ChangeLogImportSheet(sheet_name=read.name, status="ok", drawing_number=read.drawing, revision=read.revision)
    out.flags = list(read.flags)
    out.skipped_reminders = list(read.reminders)
    out.errors = [_issue(read.name, issue) for issue in read.errors]
    out.warnings = [_issue(read.name, issue) for issue in read.warnings]
    plan = SheetPlan(read=read, sheet=out)
    if read.errors or read.drawing is None or read.revision is None:
        out.status = "error"
        return plan
    drawing = read.drawing
    if drawing_key(drawing) in duplicate_drawings:
        out.errors.append(
            ChangeLogImportIssue(sheet=read.name, message=f"Drawing {drawing} is on more than one sheet.")
        )
    if len(drawing) > bom_import_service.PART_NUMBER_MAX_LENGTH:
        out.errors.append(ChangeLogImportIssue(sheet=read.name, message=f"Drawing number '{drawing}' is too long."))
        out.status = "error"
        return plan

    # The unit part: never re-pointed, never bumped.
    query = tenant_query(db, Part, company_id).filter(Part.part_number == drawing)
    if lock:
        query = query.with_for_update()
    unit = query.first()
    if unit is not None and unit.is_deleted:
        out.errors.append(
            ChangeLogImportIssue(sheet=read.name, message=f"Part {drawing} is deleted. Restore it before importing.")
        )
        unit = None
    elif unit is not None:
        reasons = []
        if unit.customer_id is not None and unit.customer_id != customer_id:
            reasons.append(f"it belongs to customer '{unit.customer_name or unit.customer_id}', not '{customer_name}'")
        if unit.drawing_number and _norm(unit.drawing_number) != _norm(drawing):
            reasons.append(f"its drawing number is '{unit.drawing_number}'")
        if (unit.revision or "").strip().upper() != read.revision:
            reasons.append(
                f"it is at revision {unit.revision or '?'}, the sheet says Rev. {read.revision} (the import never "
                "changes a revision; use the revision door)"
            )
        if reasons:
            out.errors.append(
                ChangeLogImportIssue(
                    sheet=read.name, message=f"Part {drawing} cannot take this sheet: " + "; ".join(reasons) + "."
                )
            )
        if unit.customer_id is None:
            # Owner decision (2026-12-11): an existing part is never mutated, so the import leaves a
            # customer-less unit customer-less -- and says so whether or not Unit Setup runs.
            out.flags.append(
                ChangeLogImportFlag(
                    kind="unit_customer_not_set",
                    message=(
                        f"Unit {drawing} has no customer; the import will NOT link it to '{customer_name}'. "
                        "Set it on the part by hand if it should be."
                    ),
                )
            )
        plan.unit_part = unit
        out.unit_part_id, out.unit_part_number, out.unit_part_exists = unit.id, unit.part_number, True
    out.unit_part_number = out.unit_part_number or drawing

    # The BOM: touched only when a find number the sheet names is missing from it.
    bom = _live_bom(db, company_id, unit.id) if unit is not None else None
    on_bom = _bom_lines(db, company_id, bom)
    if bom is not None:
        out.bom_id, out.bom_status = bom.id, bom.status
    line_rows = [line for line in read.rows if line.is_line and line.find]
    missing = [line for line in line_rows if line.find and line.find.upper() not in on_bom]
    component_numbers: Dict[int, str] = {}
    if on_bom:
        component_numbers = {
            row.id: row.part_number
            for row in tenant_query(db, Part, company_id)
            .filter(Part.id.in_(sorted({item.component_part_id for item in on_bom.values()})))
            .with_entities(Part.id, Part.part_number)
            .all()
        }
    if not out.errors and (unit is None or missing):
        payload = _unit_payload(read, customer_id)
        try:
            unit_plan = bom_import_service.plan_unit_setup(payload, db, company_id, lock=lock, rollback=False)
        except HTTPException as exc:
            out.errors.append(ChangeLogImportIssue(sheet=read.name, message=f"Unit setup: {exc.detail}"))
        else:
            plan.unit_payload, plan.unit_plan = payload, unit_plan
            for conflict in unit_plan.conflicts:
                out.errors.append(ChangeLogImportIssue(sheet=read.name, message=conflict))
            for warning in unit_plan.warnings:
                out.warnings.append(ChangeLogImportIssue(sheet=read.name, message=warning))
            reused = {(part.find_number or "").upper(): part for part in unit_plan.reused if part.role == "component"}
            for unit_line in unit_plan.lines:
                found = reused.get((unit_line.find_number or "").upper())
                out.lines.append(
                    ChangeLogImportLine(
                        find_number=unit_line.find_number or "",
                        outcome="add",
                        name=unit_line.name,
                        quantity=float(unit_line.item.quantity or 1),
                        part_number=unit_line.requested_number,
                        existing_part_id=found.part_id if found else None,
                        line_type=unit_line.line_type,
                        sourcing=unit_line.item.sourcing,
                        splice_group=unit_line.splice_group or None,
                    )
                )
    for line in line_rows:
        item = on_bom.get((line.find or "").upper())
        if item is not None:
            out.lines.append(
                ChangeLogImportLine(
                    find_number=line.find or "",
                    outcome="on_bom",
                    name=line.name,
                    quantity=float(item.quantity or 0),
                    part_number=component_numbers.get(item.component_part_id),
                    existing_part_id=item.component_part_id,
                    line_type=str(getattr(item.line_type, "value", item.line_type) or ""),
                    sourcing=item.sourcing,
                    splice_group=item.splice_group,
                )
            )

    _plan_entries(db, company_id, plan, unit, users, lock=lock)

    if out.errors:
        out.status = "error"
    else:
        out.plan_hash = _plan_hash(plan, customer_id, users)
    out.counts = {
        "lines_to_add": sum(1 for line in out.lines if line.outcome == "add"),
        "lines_on_bom": sum(1 for line in out.lines if line.outcome == "on_bom"),
        "entries_new": sum(1 for entry in out.entries if entry.outcome == "new"),
        "entries_already_imported": sum(1 for entry in out.entries if entry.outcome == "already_imported"),
        "entries_already_recorded": sum(1 for entry in out.entries if entry.outcome == "already_recorded"),
        "skipped_reminders": len(out.skipped_reminders),
        "flags": len(out.flags),
    }
    return plan


def _plan_entries(
    db: Session,
    company_id: int,
    plan: SheetPlan,
    unit: Optional[Part],
    users: Mapping[str, User],
    *,
    lock: bool,
) -> None:
    read, out = plan.read, plan.sheet
    assert read.drawing is not None
    occurrences: Dict[Tuple[str, str], int] = {}
    pending: List[Tuple[SheetRow, str, TextGroup, str]] = []
    for line in read.rows:
        for group_name, group in ((GROUP_ENG, line.eng), (GROUP_SUG, line.sug)):
            if group is None:
                continue
            key = (line.find_key.upper(), group_name)
            occurrences[key] = occurrences.get(key, 0) + 1
            pending.append(
                (line, group_name, group, import_ref(read.drawing, line.find_key, group_name, occurrences[key]))
            )
    refs = [ref for _, _, _, ref in pending]
    by_ref: Dict[str, PartChangeEntry] = {}
    if refs:
        query = tenant_query(db, PartChangeEntry, company_id).filter(PartChangeEntry.import_source_ref.in_(refs))
        if lock:
            query = query.with_for_update()
        by_ref = {entry.import_source_ref: entry for entry in query.all() if entry.import_source_ref}
    by_content: Dict[Tuple[str, str, str, Optional[date]], PartChangeEntry] = {}
    if unit is not None:
        # Only a LIVE app entry can stand for the sheet's row: a withdrawn or superseded one no longer
        # counts (the export hides it too), so matching it would drop the workbook's change from both
        # views. ``by_ref`` stays unfiltered on purpose -- a withdrawn IMPORTED entry still blocks a re-import.
        live = tenant_query(db, PartChangeEntry, company_id).filter(
            PartChangeEntry.part_id == unit.id,
            PartChangeEntry.status.notin_(sorted(CONTENT_MATCH_HIDDEN_STATUSES)),
        )
        for entry in live.all():
            content_key = ((entry.find_number or "").upper(), entry.kind, _key(entry.description), entry.occurred_on)
            by_content.setdefault(content_key, entry)

    initials_seen: Dict[str, Tuple[str, int]] = {}

    def count(initials: Optional[str]) -> None:
        if initials:
            raw, seen = initials_seen.get(initials.casefold(), (initials, 0))
            initials_seen[initials.casefold()] = (raw, seen + 1)

    for line, group_name, group, ref in pending:
        kind = KIND_ENGINEERING_CHANGE if group_name == GROUP_ENG else KIND_FLOOR_SUGGESTION
        if group_name == GROUP_ENG:
            status: Optional[str] = STATUS_VERIFIED if group.verified_initials is not None else STATUS_RECORDED
        else:
            status = group.status
        existing = by_ref.get(ref)
        outcome = "already_imported"
        if existing is None:
            existing = by_content.get(((line.find or "").upper(), kind, _key(group.text), group.on))
            outcome = "already_recorded" if existing is not None else "new"
        if existing is not None:
            if unit is not None and existing.part_id != unit.id:
                out.errors.append(
                    ChangeLogImportIssue(
                        sheet=read.name,
                        row=line.row,
                        message=f"Row {line.row}: {ref} was imported onto another part ({entry_label(existing.id)}).",
                    )
                )
            elif outcome == "already_imported" and _key(existing.description) != _key(group.text):
                out.warnings.append(
                    ChangeLogImportIssue(
                        sheet=read.name,
                        row=line.row,
                        message=(
                            f"Row {line.row}: the text differs from {entry_label(existing.id)}, imported earlier; "
                            "it was not updated (edit it in the ERP)."
                        ),
                    )
                )
        else:
            for issue in group.errors:
                out.errors.append(_issue(read.name, issue))
            for issue in group.warnings:
                out.warnings.append(_issue(read.name, issue))
            for initials in (group.initials, group.verified_initials, group.response_initials):
                count(initials)
        author = _person(group.initials, users)
        planned = PlannedEntry(
            row=line,
            group=group_name,
            group_data=group,
            ref=ref,
            kind=kind,
            status=status,
            outcome=outcome,
            existing=existing,
        )
        plan.entries.append(planned)
        out.entries.append(
            ChangeLogImportEntry(
                row=line.row,
                find_number=line.find,
                group=group_name,
                kind=kind,
                status=status if existing is None else existing.status,
                outcome=outcome,
                description=group.text,
                occurred_on=group.on,
                author_initials=group.initials,
                author_user_id=author.user_id,
                author_name=author.name,
                verified_on=group.verified_on,
                verified_by_initials=group.verified_initials,
                response_text=group.response_text,
                response_on=group.response_on,
                response_by_initials=group.response_initials,
                import_source_ref=ref,
                existing_entry_id=existing.id if existing is not None else None,
                existing_entry_label=entry_label(existing.id) if existing is not None else None,
            )
        )

    for folded, (raw, seen) in sorted(initials_seen.items()):
        user = users.get(folded)
        record = ChangeLogImportInitials(
            initials=raw, count=seen, user_id=user.id if user else None, user_name=user.full_name if user else None
        )
        (out.mapped_initials if user else out.unmapped_initials).append(record)


def _plan_hash(plan: SheetPlan, customer_id: int, users: Mapping[str, User]) -> str:
    """sha256 over everything the commit would write for this sheet, including the users the map resolves."""
    out = plan.sheet

    def person(initials: Optional[str]) -> Dict[str, Any]:
        return {"initials": initials, "user_id": _person(initials, users).user_id}

    body = {
        "sheet": out.sheet_name,
        "drawing": out.drawing_number,
        "revision": out.revision,
        "customer_id": customer_id,
        "unit_part_id": out.unit_part_id,
        "bom": [out.bom_id, out.bom_status],
        "lines": [line.model_dump(mode="json") for line in out.lines],
        "entries": [
            {
                "ref": entry.ref,
                "outcome": entry.outcome,
                "existing": entry.existing.id if entry.existing is not None else None,
                "kind": entry.kind,
                "status": entry.status,
                "row": entry.row.row,
                "find": entry.row.find,
                "text": hashlib.sha256(entry.group_data.text.encode("utf-8")).hexdigest(),
                "on": entry.group_data.on.isoformat() if entry.group_data.on else None,
                "author": person(entry.group_data.initials),
                "verified": [
                    entry.group_data.verified_on.isoformat() if entry.group_data.verified_on else None,
                    person(entry.group_data.verified_initials),
                ],
                "response": [
                    entry.group_data.response_text,
                    entry.group_data.response_on.isoformat() if entry.group_data.response_on else None,
                    person(entry.group_data.response_initials),
                ],
            }
            for entry in plan.entries
        ],
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- preview / commit


def _customer(db: Session, company_id: int, customer_id: int) -> Optional[str]:
    link: Dict[str, Any] = {"customer_id": customer_id}
    apply_customer_link(db, company_id, link)  # 404 for a missing / foreign / removed customer
    return link.get("customer_name")


def _duplicate_drawings(sheets: Iterable[SheetRead]) -> Set[str]:
    seen: Dict[str, int] = {}
    for sheet in sheets:
        if sheet.drawing:
            key = drawing_key(sheet.drawing)
            seen[key] = seen.get(key, 0) + 1
    return {key for key, number in seen.items() if number > 1}


def preview_import(
    db: Session,
    *,
    company_id: int,
    filename: Optional[str],
    content: bytes,
    customer_id: int,
    initials_map: Mapping[str, Optional[int]],
) -> ChangeLogImportResponse:
    """Plan every visible sheet. WRITES NOTHING (takes no ``AuditService``)."""
    customer_name = _customer(db, company_id, customer_id)
    users = resolve_initials_map(db, company_id, initials_map)
    workbook = read_workbook(content, today=company_today(db, company_id))
    duplicates = _duplicate_drawings(workbook.sheets)
    sheets = [
        plan_sheet(
            db,
            company_id,
            read,
            customer_id=customer_id,
            customer_name=customer_name,
            users=users,
            lock=False,
            duplicate_drawings=duplicates,
        ).sheet
        for read in workbook.sheets
    ]
    return ChangeLogImportResponse(
        filename=filename, source_hash=source_hash(content), sheets=sheets, skipped_sheets=workbook.skipped_sheets
    )


def parse_sheet_selection(raw_names: str, raw_hashes: str) -> Tuple[List[str], Dict[str, str]]:
    """``sheet_names`` (a JSON list) and ``expected_plan_hashes`` (a JSON object by sheet name). 422 otherwise."""
    try:
        names = json.loads(raw_names)
        hashes = json.loads(raw_hashes)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="sheet_names must be a JSON list and expected_plan_hashes a JSON object"
        ) from exc
    if not isinstance(names, list) or not names or not all(isinstance(name, str) and name for name in names):
        raise HTTPException(status_code=422, detail="sheet_names must name at least one sheet")
    if len(set(names)) != len(names):
        raise HTTPException(status_code=422, detail="sheet_names names a sheet twice")
    if not isinstance(hashes, dict) or not all(isinstance(value, str) for value in hashes.values()):
        raise HTTPException(status_code=422, detail="expected_plan_hashes must map each sheet name to its plan_hash")
    missing = [name for name in names if name not in hashes]
    if missing:
        raise HTTPException(status_code=422, detail=f"expected_plan_hashes has no hash for: {', '.join(missing)}")
    return names, {name: str(hashes[name]).strip().lower() for name in names}


class _DeferredAudit:
    """Queues Unit Setup's audit calls so every audit row is written LAST (the chain lock is global).

    The arguments are captured at call time (``_model_to_dict`` snapshots are taken eagerly by
    the caller), and :meth:`replay` writes them, in order, through the real ``AuditService``.
    """

    def __init__(self, audit: AuditService) -> None:
        self._audit = audit
        self._calls: List[Tuple[str, Tuple[Any, ...], Dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        if name in {"log_required", "log_create", "log_update", "log_delete", "log_status_change", "log"}:

            def queue(*args: Any, **kwargs: Any) -> None:
                self._calls.append((name, args, kwargs))

            return queue
        return getattr(self._audit, name)

    def replay(self) -> int:
        for name, args, kwargs in self._calls:
            getattr(self._audit, name)(*args, **kwargs)
        written = len(self._calls)
        self._calls = []
        return written


def commit_import(
    db: Session,
    *,
    company_id: int,
    user: User,
    filename: Optional[str],
    content: bytes,
    customer_id: int,
    initials_map: Mapping[str, Optional[int]],
    sheet_names: Sequence[str],
    expected_source_hash: str,
    expected_plan_hashes: Mapping[str, str],
    audit: AuditService,
) -> ChangeLogImportResponse:
    """Import the selected sheets. All-or-nothing; the CALLER commits inside ``required_audit``."""
    change_log.assert_person_writer(user)
    change_log.assert_not_badge_only(user)
    # Size / zip caps BEFORE the hash: an oversized upload is truncated by the router's bounded read,
    # so comparing its hash first would answer 409 "not the previewed file" instead of 400 "too large".
    check_xlsx_archive(content)
    content_hash = source_hash(content)
    if (expected_source_hash or "").strip().lower() != content_hash:
        raise HTTPException(
            status_code=409, detail="This file is not the one that was previewed. Preview it again, then commit."
        )
    customer_name = _customer(db, company_id, customer_id)
    users = resolve_initials_map(db, company_id, initials_map)
    workbook = read_workbook(content, today=company_today(db, company_id))
    by_name = {sheet.name: sheet for sheet in workbook.sheets}
    unknown = [name for name in sheet_names if name not in by_name]
    if unknown:
        raise HTTPException(status_code=422, detail=f"No visible sheet named: {', '.join(unknown)}")
    selected = [by_name[name] for name in sheet_names]
    duplicates = _duplicate_drawings(workbook.sheets)
    for drawing in sorted({drawing_key(sheet.drawing) for sheet in selected if sheet.drawing}):
        acquire_generator_lock(db, f"{LOCK_NAMESPACE}:{drawing}", company_id)
    plans = [
        plan_sheet(
            db,
            company_id,
            read,
            customer_id=customer_id,
            customer_name=customer_name,
            users=users,
            lock=True,
            duplicate_drawings=duplicates,
        )
        for read in selected
    ]
    errors = [error for plan in plans for error in plan.sheet.errors]
    if errors:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"{len(errors)} error(s) in the selected sheet(s); nothing was imported. "
                "Fix them and preview again.",
                "errors": [error.model_dump() for error in errors],
            },
        )
    changed = [
        plan.sheet.sheet_name
        for plan in plans
        if plan.sheet.plan_hash != expected_plan_hashes.get(plan.sheet.sheet_name)
    ]
    if changed:
        raise HTTPException(
            status_code=409,
            detail=(
                f"What the import would write for {', '.join(changed)} changed after the preview (the file, the "
                "initials map or the ERP changed). Preview it again, then commit."
            ),
        )

    deferred = _DeferredAudit(audit)
    written = {"parts": 0, "bom_lines": 0, "entries": 0, "events": 0}
    imported: List[Tuple[change_log.ImportedEntryResult, str, Dict[str, Any]]] = []
    for plan in plans:
        read = plan.read
        assert read.drawing is not None
        unit = plan.unit_part
        if plan.unit_plan is not None and plan.unit_payload is not None:
            result = bom_import_service.apply_unit_setup(
                plan.unit_payload, db, user, company_id, deferred, plan=plan.unit_plan, commit=False  # type: ignore[arg-type]
            )
            written["parts"] += result.created_parts
            written["bom_lines"] += result.created_bom_items
            unit = tenant_query(db, Part, company_id).filter(Part.id == result.assembly_part_id).one()
        if unit is None:  # pragma: no cover - a sheet with no unit part always plans Unit Setup
            raise HTTPException(status_code=409, detail=f"No unit part for {read.drawing}.")
        on_bom = _bom_lines(db, company_id, _live_bom(db, company_id, unit.id))
        new_by_row: Dict[int, PartChangeEntry] = {}
        existing_by_row: Dict[int, PartChangeEntry] = {}
        for planned in plan.entries:  # ENG before SUG on every row (planning order)
            if planned.outcome != "new":
                if planned.group == GROUP_ENG and planned.existing is not None:
                    existing_by_row[planned.row.row] = planned.existing
                continue
            group = planned.group_data
            assert group.on is not None
            item = on_bom.get((planned.row.find or "").upper()) if planned.row.find else None
            implemented_by = None
            if planned.status == STATUS_IMPLEMENTED:
                change = new_by_row.get(planned.row.row) or existing_by_row.get(planned.row.row)
                implemented_by = change.id if change is not None else None
            verification = None
            if planned.group == GROUP_ENG and group.verified_on is not None:
                verification = change_log.ImportedVerification(
                    on=group.verified_on, by=_person(group.verified_initials, users)
                )
            response = None
            if planned.group == GROUP_SUG and group.response_text and group.response_on is not None:
                response = change_log.ImportedResponse(
                    text=group.response_text,
                    on=group.response_on,
                    by=_person(group.response_initials, users),
                    decision=planned.status if planned.status in RESPONSE_DECISIONS else None,
                )
            provenance = {
                "sheet": read.name,
                "row": planned.row.row,
                "source_hash": content_hash,
                "filename": (filename or "")[:255] or None,
            }
            recorded = change_log.record_imported_entry(
                db,
                change_log.ImportedEntrySpec(
                    part_id=unit.id,
                    kind=planned.kind,
                    status=planned.status or STATUS_OPEN,
                    description=group.text,
                    occurred_on=group.on,
                    author=_person(group.initials, users),
                    import_source_ref=planned.ref,
                    find_number=planned.row.find,
                    component_part_id=item.component_part_id if item is not None else None,
                    bom_item_id=item.id if item is not None else None,
                    implemented_by_entry_id=implemented_by,
                    verification=verification,
                    response=response,
                    provenance=provenance,
                ),
                user,
                company_id=company_id,
                part=unit,
            )
            entry = recorded.entry
            if planned.group == GROUP_ENG:
                new_by_row[planned.row.row] = entry
            written["entries"] += 1
            written["events"] += 1 + (verification is not None) + (response is not None)
            imported.append(
                (
                    recorded,
                    unit.part_number,
                    {
                        "sheet": read.name,
                        "row": planned.row.row,
                        "source_hash": content_hash,
                        "legacy_initials": group.initials,
                        "initials_mapped": entry.author_id is not None,
                    },
                )
            )

    # Every audit row last: Unit Setup's, then one per entry, then the summary (only if anything was written).
    db.flush()
    deferred.replay()
    for recorded, part_number, extra in imported:
        change_log.log_entry_imported(
            db, audit, recorded.entry, extra=extra, event=recorded.imported_event, part_number=part_number
        )
    response_sheets = [plan.sheet for plan in plans]
    if any(written.values()):
        audit.log_required(
            AuditService.ACTIONS["IMPORT"],
            IMPORT_RESOURCE_TYPE,
            resource_identifier=(filename or "unit-change-log")[:255],
            description=(
                f"Unit change log import: {written['entries']} entr(ies), {written['parts']} part(s), "
                f"{written['bom_lines']} BOM line(s) from {len(plans)} sheet(s)"
            ),
            new_values=written,
            extra_data={
                "source": AUDIT_SOURCE,
                "filename": filename,
                "source_hash": content_hash,
                "sheets": [plan.sheet.sheet_name for plan in plans],
                "customer_id": customer_id,
                "skipped_reminders": sum(len(plan.sheet.skipped_reminders) for plan in plans),
                "unmapped_initials": sorted({row.initials for plan in plans for row in plan.sheet.unmapped_initials}),
            },
            company_id=company_id,
        )
    return ChangeLogImportResponse(
        filename=filename,
        source_hash=content_hash,
        committed=True,
        sheets=response_sheets,
        skipped_sheets=workbook.skipped_sheets,
        written=written,
    )


__all__ = [
    "REQUIRED_AUDIT_DETAIL",
    "check_xlsx_archive",
    "commit_import",
    "import_ref",
    "parse_initials_map",
    "parse_sheet_selection",
    "preview_import",
    "read_workbook",
]
