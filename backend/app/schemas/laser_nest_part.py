"""Request / response shapes for a laser nest's parts table (PR 6a, migration 143).

The preview carries what the PDF's text layer said (``NestPartsTablePreview``) plus the matcher's
ADVISORY proposals; nothing in a preview is a commitment. The import carries the planner's
decisions per row (``LaserNestImportPartDecision``): the row data itself is re-read from the PDF
on the server, never taken from the request.
"""

from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from app.models.laser_nest_part import FIND_NUMBER_MAX, REFERENCE_MAX
from app.schemas.base import UTCModel
from app.services.laser_nest_parts_table import MAX_ROWS

MAX_UNITS = 9_999


class NestPartCandidate(BaseModel):
    bom_item_id: int
    part_id: int
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    find_number: Optional[str] = None
    quantity_per_unit: Optional[float] = None
    not_laser_cut: bool = False


class NestPartUnit(BaseModel):
    part_id: int
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    drawing_number: Optional[str] = None


class NestPartRowPreview(BaseModel):
    """One parts-table row as read, with the matcher's proposal. ``status`` is ``proposed`` only on
    an exact, unique find-number hit; ``reason`` says why a row is ``unmatched``."""

    row_index: int
    label_no: int
    reference_raw: str
    find_number: Optional[str] = None
    flags: List[str] = Field(default_factory=list)
    description: Optional[str] = None
    stated_qty_per_unit: Optional[int] = None
    sheet_qty: int
    total_qty: int
    missing_qty: int
    weight_raw: Optional[str] = None
    dim_x_raw: Optional[str] = None
    dim_y_raw: Optional[str] = None
    qty_per_run: Optional[int] = None
    status: str = "unmatched"
    part_id: Optional[int] = None
    bom_item_id: Optional[int] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    reason: Optional[str] = None
    candidates: List[NestPartCandidate] = Field(default_factory=list)


class NestPartsTablePreview(BaseModel):
    """The deterministic read of one nest PDF's parts table. Advisory; writes nothing."""

    text_found: bool = False
    table_found: bool = False
    job: Optional[str] = None
    cnc_number: Optional[str] = None
    runs: Optional[int] = None
    sheet_x: Optional[str] = None
    sheet_y: Optional[str] = None
    thickness: Optional[str] = None
    cnc_mismatch: bool = Field(
        False, description="The CNC number printed in the parts table differs from the row's CNC number."
    )
    rows: List[NestPartRowPreview] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    unit: Optional[NestPartUnit] = None
    unit_candidates: List[NestPartUnit] = Field(default_factory=list)


class LaserNestImportPartDecision(BaseModel):
    """The planner's decision on one parts-table row (``row_index`` as the preview showed it).

    * ``part_id`` set, ``confirm`` true -- the planner confirmed that part (an API token: 403);
    * ``part_id`` set, ``confirm`` false -- stored as a proposal;
    * ``part_id`` null -- the planner cleared the row: stored unmatched.

    A row with no decision keeps the server's own proposal (``proposed`` or ``unmatched``).
    """

    row_index: int = Field(..., ge=1, le=MAX_ROWS)
    part_id: Optional[int] = Field(None, gt=0)
    confirm: bool = False

    @model_validator(mode="after")
    def _confirm_needs_a_part(self) -> "LaserNestImportPartDecision":
        if self.confirm and self.part_id is None:
            raise ValueError("a confirmed parts row needs a part_id")
        return self


class NestPartsMatchRow(BaseModel):
    row_index: int = Field(..., ge=1, le=MAX_ROWS)
    reference_raw: str = Field(..., min_length=1, max_length=REFERENCE_MAX)
    sheet_qty: int = Field(0, ge=0)
    total_qty: int = Field(0, ge=0)
    missing_qty: int = Field(0, ge=0)


class NestPartsMatchNest(BaseModel):
    key: str = Field(..., min_length=1, max_length=1000)
    job: Optional[str] = Field(None, max_length=120)
    runs: Optional[int] = Field(None, ge=1)
    rows: List[NestPartsMatchRow] = Field(default_factory=list, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def _unique_row_indexes(self) -> "NestPartsMatchNest":
        seen: set[int] = set()
        for row in self.rows:
            if row.row_index in seen:
                raise ValueError(f"nest {self.key!r}: row_index {row.row_index} appears more than once")
            seen.add(row.row_index)
        return self


class NestPartsMatchRequest(BaseModel):
    """``POST /laser-nests/parts/match`` -- re-run the matcher after the planner picks a unit or types
    the unit count. A pure read: nothing is written."""

    unit_part_id: Optional[int] = Field(None, gt=0)
    units: Optional[int] = Field(None, ge=1, le=MAX_UNITS)
    nests: List[NestPartsMatchNest] = Field(..., min_length=1, max_length=50)

    @model_validator(mode="after")
    def _unique_keys(self) -> "NestPartsMatchRequest":
        # The response is keyed by ``key``; a repeated key would silently overwrite a nest.
        seen: set[str] = set()
        for nest in self.nests:
            if nest.key in seen:
                raise ValueError(f"nest key {nest.key!r} appears more than once")
            seen.add(nest.key)
        return self


class NestPartsMatchNestResult(BaseModel):
    key: str
    unit: Optional[NestPartUnit] = None
    unit_candidates: List[NestPartUnit] = Field(default_factory=list)
    rows: List[NestPartRowPreview] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class NestPartsMatchResponse(BaseModel):
    nests: List[NestPartsMatchNestResult]
    quantity_warnings: List[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# PR 6b reads: a part's Nests tab, the unmatched worklist, the floor line.
# --------------------------------------------------------------------------- #
PartNestEntrySource = Literal["live", "record"]
UnmatchedNestPartStatus = Literal["unmatched", "proposed"]


class PartNestEntry(UTCModel):
    """One nest that cuts (or cut) the part.

    ``source`` ``live`` is a current ``laser_nest_parts`` row on a live nest of a live work order
    (``status`` proposed or confirmed); ``record`` is the newest ledger record for a nest with no
    such live row -- the nest was re-imported, replaced without this part, deleted, or its work
    order hard-deleted (``event`` says which). ``nest_exists`` is false when the nest is no longer
    live. A PDF the caller may not open is reported as no PDF: ``document_id`` and
    ``reference_raw`` null, ``has_document`` false.
    """

    source: PartNestEntrySource
    laser_nest_id: Optional[int] = None
    nest_exists: bool
    nest_label: str
    nest_name: Optional[str] = None
    cnc_number: Optional[str] = None
    revision: Optional[str] = None
    status: Optional[str] = Field(None, description="live rows: proposed / confirmed")
    event: Optional[str] = Field(
        None, description="record rows: confirmed / replaced / superseded_by_import / work_order_deleted"
    )
    match_source: Optional[str] = None
    row_index: Optional[int] = None
    find_number: Optional[str] = None
    reference_raw: Optional[str] = None
    sheet_qty: Optional[int] = Field(None, description="Pieces this program makes across all its runs (not per sheet)")
    qty_per_run: Optional[int] = Field(None, description="sheet_qty / runs when it divides exactly (live rows only)")
    total_qty: Optional[int] = Field(None, description="The whole job's pieces, repeated on every nest of the job")
    missing_qty: Optional[int] = None
    planned_runs: Optional[int] = None
    completed_runs: Optional[float] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    work_order_status: Optional[str] = None
    unit_number: Optional[str] = None
    unit_part_id: Optional[int] = None
    unit_part_number: Optional[str] = None
    document_id: Optional[int] = None
    has_document: bool = False
    confirmed_by: Optional[int] = None
    confirmed_by_name: Optional[str] = None
    confirmed_at: Optional[datetime] = None
    recorded_at: Optional[datetime] = Field(None, description="record rows: when the ledger row was written")
    # Same-as reads (PR 10a, ``include_same_as=true``): the member of the part's same-as group the row
    # names. Null otherwise.
    member_part_id: Optional[int] = None
    member_part_number: Optional[str] = None


class PartNestListResponse(UTCModel):
    items: List[PartNestEntry]
    total: int
    live_count: int
    record_count: int


class UnmatchedNestPartRow(UTCModel):
    """One parts-table row a planner still has to decide (``status`` unmatched or proposed).

    ``reason`` / ``candidates`` are the matcher re-run on the unit's LIVE BOM at read time
    (advisory, nothing written); ``version`` is the row's optimistic-lock value.
    """

    id: int
    laser_nest_id: int
    row_index: int
    status: str
    match_source: str
    version: int
    nest_label: str
    nest_name: Optional[str] = None
    cnc_number: Optional[str] = None
    revision: Optional[str] = None
    work_order_id: int
    work_order_number: str
    work_order_status: Optional[str] = None
    parent_work_order_id: Optional[int] = None
    unit_number: Optional[str] = None
    unit_part_id: Optional[int] = None
    unit_part_number: Optional[str] = None
    unit_part_name: Optional[str] = None
    find_number: Optional[str] = None
    flags: List[str] = Field(default_factory=list)
    reference_raw: Optional[str] = Field(None, description="Null when the caller may not open the nest PDF")
    sheet_qty: Optional[int] = None
    total_qty: Optional[int] = None
    missing_qty: Optional[int] = None
    runs_at_parse: Optional[int] = None
    part_id: Optional[int] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    reason: Optional[str] = None
    candidates: List[NestPartCandidate] = Field(default_factory=list)
    has_document: bool = False
    created_at: Optional[datetime] = None


class UnmatchedNestPartListResponse(UTCModel):
    items: List[UnmatchedNestPartRow]
    total: int
    limit: int
    offset: int
    # The unit BOM lines a picker offers, once per unit on the page (keyed by unit part id as a string).
    unit_lines: Dict[str, List[NestPartCandidate]] = Field(default_factory=dict)


class LaserNestPartUpdate(BaseModel):
    """A planner's decision on one stored parts-table row (``PUT /laser-nests/parts/{nest_part_id}``).

    ``part_id`` null clears the row to ``unmatched``; a part with ``confirm`` false leaves it
    ``proposed``; ``confirm`` true confirms it (a part is required). ``version`` is the row's
    optimistic-lock value as last read (409 when it moved).
    """

    part_id: Optional[int] = Field(None, gt=0)
    confirm: bool = False
    version: int = Field(..., ge=1)

    @model_validator(mode="after")
    def _confirm_needs_part(self) -> "LaserNestPartUpdate":
        if self.confirm and self.part_id is None:
            raise ValueError("confirm requires a part_id")
        return self


class LaserNestPartResponse(UTCModel):
    """One stored parts-table row of a live nest (office read). ``reference_raw`` is null when the
    caller may not open the nest PDF, or the nest has none."""

    id: int
    laser_nest_id: int
    row_index: int
    status: str
    match_source: str
    part_id: Optional[int] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    unit_part_id: Optional[int] = None
    unit_part_number: Optional[str] = None
    bom_item_id: Optional[int] = None
    find_number: Optional[str] = None
    find_flags: List[str] = Field(default_factory=list)
    reference_raw: Optional[str] = None
    sheet_qty: Optional[int] = None
    total_qty: Optional[int] = None
    missing_qty: Optional[int] = None
    runs_at_parse: Optional[int] = None
    confirmed_by: Optional[int] = None
    confirmed_by_name: Optional[str] = None
    confirmed_at: Optional[datetime] = None
    version: int


class FloorNestPartLine(BaseModel):
    """One CONFIRMED parts line on a floor (kiosk / crew station) nest payload. Controlled part
    identity and quantities only -- never the raw PDF reference text."""

    find_number: Optional[str] = None
    part_id: int
    part_number: str
    part_name: Optional[str] = None
    sheet_qty: Optional[int] = None
    qty_per_run: Optional[int] = None
    total_qty: Optional[int] = None


__all__ = [
    "FIND_NUMBER_MAX",
    "FloorNestPartLine",
    "LaserNestPartResponse",
    "LaserNestPartUpdate",
    "PartNestEntry",
    "PartNestListResponse",
    "UnmatchedNestPartListResponse",
    "UnmatchedNestPartRow",
    "LaserNestImportPartDecision",
    "MAX_UNITS",
    "NestPartCandidate",
    "NestPartRowPreview",
    "NestPartsMatchRequest",
    "NestPartsMatchResponse",
    "NestPartsTablePreview",
    "NestPartUnit",
]
