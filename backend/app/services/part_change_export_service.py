"""A part's change log as an XLSX in the unit change log workbook's own layout (PR 4d).

Two halves:

* :func:`load_change_log_sheet` -- the one database read: the part (a soft-deleted one included;
  the log is a record), its live BOM's lines (the requested revision's BOM, PR 7c) with their
  component names, the entries (optionally one revision's) and the latest ``verified`` /
  ``responded`` event per entry, all tenant-scoped.
  Withdrawn and superseded entries are left off the sheet (it shows the live log; the ERP keeps
  the full history). Over :data:`MAX_EXPORT_ENTRIES` entries is a 400, never a truncated file.
* :func:`build_change_log_workbook` -- pure: plain data in, ``.xlsx`` bytes out. Columns A-R as
  the workbook had them, the row-4 group merges (only the top-left cell of a merge is written),
  fills, frozen at G6, an autofilter and the STATUS dropdown. One row per BOM line; a second
  change or suggestion on the same item goes on a CONTINUATION row (A repeated, B-F blank),
  never joined into one cell. Every string goes through ``export_safety.write_cell`` and the
  workbook through ``harden_workbook``, so no cell is ever a formula. G2 ("Last Updated") is a
  computed VALUE, never a formula.

MATL THK / MATL TYPE (B / C) are blank apart from the derived words ``Hardware`` and ``SUPPLIED``:
``parts`` has no material column (owner decision Q2, 2026-12-10). No document is named, so a
restricted document's title can never reach the file. The importer accepts this file back: a
preview of an export shows everything "already imported" / "already recorded".
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem, BOMSourcing, live_active_bom_first
from app.models.part import Part
from app.models.part_change import (
    EVENT_RESPONDED,
    EVENT_VERIFIED,
    KIND_ENGINEERING_CHANGE,
    STATUS_SUPERSEDED,
    STATUS_VERIFIED,
    STATUS_WITHDRAWN,
    PartChangeEntry,
    PartChangeEvent,
    entry_label,
)
from app.models.user import User
from app.services.export_safety import harden_workbook, write_cell

MAX_EXPORT_ENTRIES = 10_000
# ``/exports/bom/export`` refuses the same ambiguity 409 (and there it can be resolved by bom_id).
AMBIGUOUS_BOM_REVISION_DETAIL = (
    "More than one live BOM of this part carries that revision label, so the change log cannot tell whose "
    "lines to show. Relabel or delete one of them, or export each BOM from the BOM tab."
)

EXPORT_COLUMNS = (
    "item_number",
    "material_thickness",
    "material_type",
    "quantity_per_unit",
    "spliced_outsourced",
    "part_name",
    "engineering_change",
    "date_of_change",
    "initials",
    "date_verified",
    "verified_initials",
    "floor_suggestion",
    "date_of_note",
    "suggestion_initials",
    "status",
    "engineering_response",
    "date_of_response",
    "response_initials",
)
HIDDEN_STATUSES = frozenset({STATUS_WITHDRAWN, STATUS_SUPERSEDED})
STATUS_LABELS = {
    "open": "Open",
    "under_review": "Under Review",
    "approved": "Approved",
    "rejected": "Rejected",
    "implemented": "Implemented",
}
WHOLE_UNIT = "UNIT"
SHEET_TITLE_MAX = 31
_SHEET_TITLE_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")

HEADERS = (
    "ITEM #",
    "MATL THK",
    "MATL TYPE",
    "QTY per UNIT",
    "SPLICED / OUTSOURCED",
    "PART NAME / DESCRIPTION",
    "CHANGES MADE FROM ORIGINAL DRAWING/FILES",
    "DATE OF\nCHANGE",
    "INITIALS",
    "DATE\nVERIFIED",
    "INITIALS",
    "WHAT NEEDS TO CHANGE",
    "DATE OF\nNOTE",
    "INITIALS",
    "STATUS",
    "ENGINEERING RESPONSE",
    "DATE OF\nRESPONSE",
    "INITIALS",
)
GROUPS = (
    ("G4:I4", 7, "ENGINEERING CHANGES", "C55A11"),
    ("J4:K4", 10, "PRODUCTION VERIFIED ENG. CHANGE", "BF8F00"),
    ("L4:N4", 12, "PRODUCTION FLOOR SUGGESTIONS", "548235"),
    ("O4:R4", 15, "ENGINEERING RESPONSE TO SUGGESTION", "7030A0"),
)
# (first column, last column, header fill, data fill)
BANDS = (
    (1, 6, "D9E1F2", None),
    (7, 9, "F4B183", "FCE4D6"),
    (10, 11, "FFD966", "FFF2CC"),
    (12, 14, "A9D08E", "E2EFDA"),
    (15, 18, "B4A7D6", "E4DFEC"),
)
WIDTHS = (9.1, 23.7, 9.3, 17.3, 14.1, 49.3, 40.7, 13.7, 11.9, 14.9, 11.9, 40.7, 13.7, 11.9, 18.1, 40.7, 14.9, 11.9)
DATE_FORMAT = "mm-dd-yy"
DATE_COLUMNS = (8, 10, 13, 17)


@dataclass
class LineRow:
    find_number: str
    item_number: int
    quantity: float
    name: Optional[str]
    hardware: bool
    supplied: bool
    spliced: bool
    outsourced: bool


@dataclass
class EntryRow:
    id: int
    kind: str
    status: str
    find_number: Optional[str]
    description: str
    occurred_on: Optional[date]
    initials: Optional[str]
    implemented_by_entry_id: Optional[int] = None
    verified_on: Optional[date] = None
    verified_by: Optional[str] = None
    response_text: Optional[str] = None
    response_on: Optional[date] = None
    response_by: Optional[str] = None


@dataclass
class ChangeLogSheet:
    drawing_number: str
    revision: str
    lines: List[LineRow] = field(default_factory=list)
    entries: List[EntryRow] = field(default_factory=list)
    # The BOM whose lines are laid out (None: the part has no live BOM). Its own label is printed
    # beside C3 whenever it differs from ``revision``, so a fallback is never read as that revision's.
    bom_id: Optional[int] = None
    bom_revision: Optional[str] = None


def _clean(value: Optional[str]) -> Optional[str]:
    text = (value or "").strip()
    return text or None


def load_change_log_sheet(db: Session, company_id: int, part: Part, *, revision: Optional[str]) -> ChangeLogSheet:
    """Everything the sheet shows for ``part``, read tenant-scoped. Pure read; 400 over the entry cap."""
    entries_query = tenant_query(db, PartChangeEntry, company_id).filter(PartChangeEntry.part_id == part.id)
    if revision:
        entries_query = entries_query.filter(func.upper(PartChangeEntry.part_revision) == revision.strip().upper())
    entries = (
        entries_query.filter(PartChangeEntry.status.notin_(sorted(HIDDEN_STATUSES)))
        .order_by(PartChangeEntry.occurred_on, PartChangeEntry.id)
        .limit(MAX_EXPORT_ENTRIES + 1)
        .all()
    )
    if len(entries) > MAX_EXPORT_ENTRIES:
        raise HTTPException(
            status_code=400, detail=f"This change log has more than {MAX_EXPORT_ENTRIES} entries; filter by revision."
        )

    # Latest verified / responded event per entry: imported people live there as legacy initials.
    latest: Dict[Tuple[int, str], PartChangeEvent] = {}
    if entries:
        for event in (
            tenant_query(db, PartChangeEvent, company_id)
            .filter(
                PartChangeEvent.entry_id.in_([entry.id for entry in entries]),
                PartChangeEvent.kind.in_((EVENT_VERIFIED, EVENT_RESPONDED)),
            )
            .order_by(PartChangeEvent.created_at, PartChangeEvent.id)
            .all()
        ):
            latest[(event.entry_id, event.kind)] = event
    user_ids = {entry.author_id for entry in entries} | {entry.verified_by for entry in entries}
    user_ids |= {entry.response_by for entry in entries} | {event.actor_id for event in latest.values()}
    user_ids.discard(None)
    # Names for users named on this company's rows (a platform account may sit in another company).
    names = (
        {user.id: user.full_name for user in db.query(User).filter(User.id.in_(sorted(user_ids))).all()}
        if user_ids
        else {}
    )

    def person(initials: Optional[str], user_id: Optional[int], fallback: Optional[str] = None) -> Optional[str]:
        return _clean(initials) or (names.get(user_id) if user_id else None) or _clean(fallback)

    rows: List[EntryRow] = []
    for entry in entries:
        row = EntryRow(
            id=entry.id,
            kind=entry.kind,
            status=entry.status,
            find_number=_clean(entry.find_number),
            # A copy carried to a same-as part (PR 10b) says where it came from, in the change's own cell.
            description=(
                f"{entry.description} (carried from {entry_label(entry.carried_from_entry_id)})"
                if entry.carried_from_entry_id is not None
                else entry.description
            ),
            occurred_on=entry.occurred_on,
            initials=person(entry.legacy_initials, entry.author_id, entry.author_name),
            implemented_by_entry_id=entry.implemented_by_entry_id,
        )
        if entry.kind == KIND_ENGINEERING_CHANGE and entry.status == STATUS_VERIFIED:
            verified = latest.get((entry.id, EVENT_VERIFIED))
            row.verified_on = verified.occurred_on if verified is not None else None
            row.verified_by = (
                person(verified.legacy_initials, verified.actor_id, verified.actor_name)
                if verified is not None
                else person(None, entry.verified_by)
            )
        if entry.response_text:
            responded = latest.get((entry.id, EVENT_RESPONDED))
            row.response_text = entry.response_text
            row.response_on = entry.response_on
            row.response_by = (
                person(responded.legacy_initials, responded.actor_id, responded.actor_name)
                if responded is not None
                else person(None, entry.response_by)
            )
        rows.append(row)

    lines: List[LineRow] = []
    bom = sheet_bom(db, company_id, part, revision=revision)
    if bom is not None:
        items = (
            tenant_query(db, BOMItem, company_id)
            .filter(BOMItem.bom_id == bom.id)
            .order_by(BOMItem.item_number, BOMItem.find_number, BOMItem.id)
            .all()
        )
        component_ids = sorted({item.component_part_id for item in items})
        components = (
            {
                component.id: component
                for component in tenant_query(db, Part, company_id).filter(Part.id.in_(component_ids)).all()
            }
            if component_ids
            else {}
        )
        for item in items:
            find = _clean(item.find_number)
            if find is None:
                continue
            component = components.get(item.component_part_id)
            sourcing = str(getattr(item.sourcing, "value", item.sourcing) or "")
            line_type = str(getattr(item.line_type, "value", item.line_type) or "")
            lines.append(
                LineRow(
                    find_number=find,
                    item_number=item.item_number or 0,
                    quantity=float(item.quantity or 0),
                    name=component.name if component is not None else None,
                    hardware=line_type == "hardware",
                    supplied=sourcing == BOMSourcing.CUSTOMER_SUPPLIED.value,
                    spliced=bool(_clean(item.splice_group)),
                    outsourced=sourcing == BOMSourcing.OUTSOURCED.value,
                )
            )
    return ChangeLogSheet(
        drawing_number=_clean(part.drawing_number) or part.part_number,
        # The filter matched case-insensitively and labels are stored upper-cased: echo the stored form.
        revision=(_clean(revision) or "").upper() or _clean(part.revision) or "",
        lines=lines,
        entries=rows,
        bom_id=bom.id if bom is not None else None,
        bom_revision=(_clean(bom.revision) or "") if bom is not None else None,
    )


def sheet_bom(db: Session, company_id: int, part: Part, *, revision: Optional[str]) -> Optional[BOM]:
    """The BOM whose lines the sheet lays out (PR 7c: by revision).

    With a ``revision``, the part's live BOM at that label (trimmed, case-insensitive), so an
    export of rev 0 lists rev 0's lines once rev 1 is active; two live BOMs sharing the label is a
    409, exactly as ``/exports/bom/export`` refuses it, so the two exports never disagree about
    which lines a revision has. Without one -- or when no BOM carries the label (a pre-144 BOM
    labelled ``A`` against part revision ``0``, an entries-only revision) -- the active BOM, else
    the newest live one (migration 144). That fallback is DISCLOSED: the sheet prints the BOM's
    own label next to the requested one (:func:`build_change_log_workbook`) and the export's
    audit row records which BOM's lines were disclosed.
    """
    live = tenant_query(db, BOM, company_id).filter(BOM.part_id == part.id, BOM.is_deleted == False)  # noqa: E712
    label = (revision or "").strip().upper()
    if label:
        matches = (
            live.filter(func.upper(func.trim(BOM.revision)) == label).order_by(*live_active_bom_first()).limit(2).all()
        )
        if len(matches) > 1:
            raise HTTPException(status_code=409, detail=AMBIGUOUS_BOM_REVISION_DETAIL)
        if matches:
            return matches[0]
    return live.order_by(*live_active_bom_first()).first()


def bom_label_differs(sheet: ChangeLogSheet) -> bool:
    """True when the laid-out BOM's own label is not the sheet's revision (a disclosed fallback)."""
    if sheet.bom_revision is None:
        return False
    return sheet.bom_revision.strip().upper() != (sheet.revision or "").strip().upper()


def sheet_title(drawing_number: str, revision: str) -> str:
    """``"<drawing> Rev. <rev>"`` with Excel's forbidden title characters replaced and cut to 31."""
    title = _SHEET_TITLE_FORBIDDEN.sub("_", f"{drawing_number} Rev. {revision}".strip())
    return title[:SHEET_TITLE_MAX].strip() or "Change Log"


def _item_value(find: str) -> Any:
    return int(find) if find.isdigit() and len(find) < 10 else find


def _layout(sheet: ChangeLogSheet) -> List[Tuple[Optional[LineRow], str, Optional[EntryRow], Optional[EntryRow]]]:
    """``(line or None, A value, change, suggestion)`` per sheet row, in order."""
    changes: Dict[str, List[EntryRow]] = {}
    suggestions: Dict[str, List[EntryRow]] = {}
    for entry in sheet.entries:
        key = (entry.find_number or WHOLE_UNIT).upper()
        (changes if entry.kind == KIND_ENGINEERING_CHANGE else suggestions).setdefault(key, []).append(entry)

    rows: List[Tuple[Optional[LineRow], str, Optional[EntryRow], Optional[EntryRow]]] = []

    def place(line: Optional[LineRow], label: str) -> None:
        key = label.upper()
        item_changes = changes.pop(key, [])
        item_suggestions = suggestions.pop(key, [])
        count = max(1, len(item_changes), len(item_suggestions))
        slots: List[Optional[EntryRow]] = [None] * count
        rest: List[EntryRow] = []
        change_rows = {change.id: index for index, change in enumerate(item_changes)}
        for suggestion in item_suggestions:
            index = change_rows.get(suggestion.implemented_by_entry_id or -1)
            if index is not None and slots[index] is None:
                slots[index] = suggestion
            else:
                rest.append(suggestion)
        for suggestion in rest:
            free = slots.index(None)
            slots[free] = suggestion
        for index in range(count):
            change = item_changes[index] if index < len(item_changes) else None
            rows.append((line if index == 0 else None, label, change, slots[index]))

    for line in sheet.lines:
        place(line, line.find_number)
    for key in sorted(set(changes) | set(suggestions), key=lambda value: (value == WHOLE_UNIT, value)):
        first = (changes.get(key) or suggestions.get(key) or [None])[0]
        place(None, first.find_number if first is not None and first.find_number else WHOLE_UNIT)
    return rows


def build_change_log_workbook(sheet: ChangeLogSheet) -> bytes:
    """The sheet as ``.xlsx`` bytes. Pure (no database)."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_title(sheet.drawing_number, sheet.revision)
    bold = Font(bold=True)
    thin = Side(style="thin")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="center", horizontal="center")

    write_cell(worksheet, 1, 1, "UNIT CHANGE LOG").font = Font(bold=True, size=14)
    write_cell(worksheet, 2, 1, "Unit / Drawing #:").font = bold
    write_cell(worksheet, 2, 3, sheet.drawing_number)
    write_cell(worksheet, 3, 1, "Current Revision:").font = bold
    write_cell(worksheet, 3, 3, f"Rev. {sheet.revision}")
    if bom_label_differs(sheet):
        # Never let another revision's lines read as this one's: name the BOM they came from.
        bom_label = f"Rev. {sheet.bom_revision}" if sheet.bom_revision else "an unlabelled BOM"
        write_cell(worksheet, 3, 4, f"BOM lines: {bom_label}").font = Font(bold=True, color="C8352B")
    write_cell(worksheet, 4, 1, f"{sheet.drawing_number}  Rev. {sheet.revision}").font = Font(bold=True, size=14)
    write_cell(worksheet, 2, 6, "Last Updated:").font = bold
    write_cell(worksheet, 3, 6, "File Owner:").font = bold
    dates = [
        value
        for entry in sheet.entries
        for value in (entry.occurred_on, entry.verified_on, entry.response_on)
        if value is not None
    ]
    last = write_cell(worksheet, 2, 7, max(dates) if dates else None)
    last.number_format = 'm/d/yyyy;;"No entries yet"'

    for cell_range, column, label, colour in GROUPS:
        worksheet.merge_cells(cell_range)
        anchor = write_cell(worksheet, 4, column, label)  # only the top-left cell of a merge is writable
        anchor.font = Font(bold=True, color="FFFFFF")
        anchor.fill = PatternFill("solid", fgColor=colour)
        anchor.alignment = wrap
    for column, label in enumerate(HEADERS, start=1):
        cell = write_cell(worksheet, 5, column, label)
        cell.font = bold
        cell.alignment = wrap
        cell.border = border
        for first, last_column, header_fill, _ in BANDS:
            if first <= column <= last_column:
                cell.fill = PatternFill("solid", fgColor=header_fill)
    for index, width in enumerate(WIDTHS, start=1):
        worksheet.column_dimensions[chr(64 + index)].width = width
    worksheet.row_dimensions[1].height = 18.75
    worksheet.row_dimensions[4].height = 32.1
    worksheet.row_dimensions[5].height = 45

    row_number = 5
    for line, label, change, suggestion in _layout(sheet):
        row_number += 1
        values: List[Any] = [None] * 18
        values[0] = _item_value(label)
        if line is not None:
            values[1] = "Hardware" if line.hardware else None
            values[2] = "SUPPLIED" if line.supplied else None
            values[3] = int(line.quantity) if float(line.quantity).is_integer() else line.quantity
            values[4] = (
                "SPLICED / OUTSOURCED"
                if line.spliced and line.outsourced
                else "SPLICED" if line.spliced else "OUTSOURCED" if line.outsourced else None
            )
            values[5] = line.name
        if change is not None:
            values[6], values[7], values[8] = change.description, change.occurred_on, change.initials
            values[9], values[10] = change.verified_on, change.verified_by
        if suggestion is not None:
            values[11], values[12], values[13] = suggestion.description, suggestion.occurred_on, suggestion.initials
            values[14] = STATUS_LABELS.get(suggestion.status, suggestion.status)
            values[15], values[16], values[17] = (
                suggestion.response_text,
                suggestion.response_on,
                suggestion.response_by,
            )
        for column, value in enumerate(values, start=1):
            cell = write_cell(worksheet, row_number, column, value)
            cell.border = border
            if column in DATE_COLUMNS:
                cell.number_format = DATE_FORMAT
            for first, last_column, _, data_fill in BANDS:
                if data_fill and first <= column <= last_column:
                    cell.fill = PatternFill("solid", fgColor=data_fill)

    last_row = max(row_number, 6)
    worksheet.freeze_panes = "G6"
    worksheet.auto_filter.ref = f"A5:R{last_row}"
    status_list = DataValidation(
        type="list",
        formula1='"Open,Under Review,Approved,Rejected,Implemented"',
        allow_blank=True,
        errorTitle="Status",
        error="Pick a value from the dropdown: Open, Under Review, Approved, Rejected or Implemented.",
    )
    status_list.add(f"O6:O{last_row}")
    worksheet.add_data_validation(status_list)
    dated = DataValidation(
        type="date",
        operator="greaterThanOrEqual",
        formula1="43831",
        allow_blank=True,
        errorTitle="Date",
        error="Enter a date, e.g. 11/30/2026.",
    )
    for letter in ("H", "J", "M", "Q"):
        dated.add(f"{letter}6:{letter}{last_row}")
    worksheet.add_data_validation(dated)

    harden_workbook(workbook)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def export_filename(part_number: str, revision: str) -> str:
    return f"{part_number}-Rev{revision}-change-log.xlsx" if revision else f"{part_number}-change-log.xlsx"


__all__: Sequence[str] = (
    "EXPORT_COLUMNS",
    "AMBIGUOUS_BOM_REVISION_DETAIL",
    "ChangeLogSheet",
    "EntryRow",
    "LineRow",
    "build_change_log_workbook",
    "bom_label_differs",
    "export_filename",
    "load_change_log_sheet",
    "sheet_title",
)
