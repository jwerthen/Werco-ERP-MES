"""Unit change log workbook import (PR 4d): the preview / commit response.

The preview and the commit answer the same shape: one plan per visible sheet, each with its own
``plan_hash``, plus the file's ``source_hash``. ``committed`` is ``True`` only on a commit, and
``written`` then counts what that commit wrote (all zero on a re-run of an imported sheet).
"""

from datetime import date
from typing import Dict, List, Optional

from pydantic import Field

from app.schemas.base import UTCModel


class ChangeLogImportIssue(UTCModel):
    """A refusal (``errors``) or a note (``warnings``), with the cell it is about when there is one."""

    sheet: Optional[str] = None
    row: Optional[int] = None
    column: Optional[str] = None
    message: str


class ChangeLogImportFlag(UTCModel):
    """Something the preview shows for a person to judge. Never fixed or acted on by the import."""

    kind: str = Field(
        ...,
        description=(
            "splice_same_size | sub_item_not_spliced | cell_comment | blank_status | drawing_mismatch | "
            "revision_mismatch | float_item_number | unit_customer_not_set"
        ),
    )
    row: Optional[int] = None
    cell: Optional[str] = None
    message: str


class ChangeLogImportInitials(UTCModel):
    """One raw initials value the sheet writes, how often, and who it maps to (``None`` = kept as written)."""

    initials: str
    count: int
    user_id: Optional[int] = None
    user_name: Optional[str] = None


class ChangeLogImportLine(UTCModel):
    """A BOM line the sheet's item block names: added by the import, or already on the unit's BOM."""

    find_number: str
    outcome: str = Field(..., description="add | on_bom")
    name: Optional[str] = None
    quantity: Optional[float] = None
    part_number: Optional[str] = None
    existing_part_id: Optional[int] = None
    line_type: Optional[str] = None
    sourcing: Optional[str] = None
    splice_group: Optional[str] = None


class ChangeLogImportEntry(UTCModel):
    """One change-text group (ENG = columns G-K, SUG = L-R) and what the import does with it."""

    row: int
    find_number: Optional[str] = Field(None, description="None = a whole-unit entry (item # UNIT)")
    group: str = Field(..., description="eng | sug")
    kind: str
    status: Optional[str] = None
    outcome: str = Field(..., description="new | already_imported | already_recorded")
    description: str
    occurred_on: Optional[date] = None
    author_initials: Optional[str] = None
    author_user_id: Optional[int] = None
    author_name: Optional[str] = None
    verified_on: Optional[date] = None
    verified_by_initials: Optional[str] = None
    response_text: Optional[str] = None
    response_on: Optional[date] = None
    response_by_initials: Optional[str] = None
    import_source_ref: str
    existing_entry_id: Optional[int] = None
    existing_entry_label: Optional[str] = None


class ChangeLogImportReminder(UTCModel):
    """A "log it" reminder cell: text with no date and no initials. Skipped, never imported."""

    row: int
    find_number: Optional[str] = None
    column: str
    text: str


class ChangeLogImportSheet(UTCModel):
    sheet_name: str
    status: str = Field(..., description="ok | error (an error sheet cannot be committed)")
    plan_hash: Optional[str] = Field(None, description="Echo it back to commit this sheet; None on an error sheet")
    drawing_number: Optional[str] = None
    revision: Optional[str] = None
    unit_part_id: Optional[int] = None
    unit_part_number: Optional[str] = None
    unit_part_exists: bool = False
    bom_id: Optional[int] = None
    bom_status: Optional[str] = None
    lines: List[ChangeLogImportLine] = Field(default_factory=list)
    entries: List[ChangeLogImportEntry] = Field(default_factory=list)
    skipped_reminders: List[ChangeLogImportReminder] = Field(default_factory=list)
    flags: List[ChangeLogImportFlag] = Field(default_factory=list)
    unmapped_initials: List[ChangeLogImportInitials] = Field(default_factory=list)
    mapped_initials: List[ChangeLogImportInitials] = Field(default_factory=list)
    errors: List[ChangeLogImportIssue] = Field(default_factory=list)
    warnings: List[ChangeLogImportIssue] = Field(default_factory=list)
    counts: Dict[str, int] = Field(default_factory=dict)


class ChangeLogImportResponse(UTCModel):
    filename: Optional[str] = None
    source_hash: str
    committed: bool = False
    sheets: List[ChangeLogImportSheet] = Field(default_factory=list)
    skipped_sheets: List[str] = Field(default_factory=list, description="Hidden sheets, never read")
    written: Dict[str, int] = Field(default_factory=dict)
