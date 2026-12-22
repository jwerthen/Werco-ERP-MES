"""Request / response shapes for the laser nest parts backfill (PR 6c, no migration).

Nests imported before PR 6 carry no ``laser_nest_parts`` rows, though their stored nest PDF prints
the parts table. The backfill re-reads THAT stored PDF (``LaserNest.document_id``; never a file on
disk the caller names, never AI), shows the matcher's proposals for review, and records what a
planner accepted:

* ``POST /laser-nests/parts/backfill/preview`` -- a pure read: one page of live nests that have a
  PDF the caller may open and no parts rows yet, each with its parsed table and the matcher's
  ADVISORY proposals. Writes nothing.
* ``POST /laser-nests/parts/backfill/commit`` -- per nest, the rows the planner ACCEPTED
  (``row_index`` + ``part_id``). Accepted rows are stored ``confirmed``; every other row of the
  table is stored ``unmatched`` (no part), so it reaches the unmatched worklist rather than
  becoming an unreviewed proposal. The row data is re-read from the stored PDF on the server, never
  taken from the request.
* ``POST /laser-nests/parts/backfill/commit-unit`` -- tag the assembly / unit only. Every table
  row is stored ``unmatched`` with ``unit_part_id``; no part is confirmed. Same CAS, visibility
  and required-audit rules as the full commit (audit ``source: backfill_unit``).
"""

from typing import List, Optional

from pydantic import BaseModel, Field, model_validator

from app.schemas.base import UTCModel
from app.schemas.laser_nest_part import MAX_UNITS, NestPartsTablePreview
from app.services.laser_nest_parts_ai_service import TOKEN_MAX_CHARS
from app.services.laser_nest_parts_table import MAX_ROWS

# Each nest is one bounded child-process read of its stored PDF, run synchronously.
BACKFILL_MAX_PAGE = 25
BACKFILL_DEFAULT_PAGE = 10
BACKFILL_MAX_COMMIT_NESTS = 25


class LaserNestPartsBackfillPreviewRequest(BaseModel):
    """Which nests to read. ``unit_part_id`` / ``units`` apply to every nest on the page -- narrow
    to one job with ``work_order_id`` before typing a unit count (owner decision Q2: blank skips the
    quantity check)."""

    work_order_id: Optional[int] = Field(None, gt=0, description="Only nests on this work order.")
    unit_part_id: Optional[int] = Field(None, gt=0, description="The unit to match against (else the job prefix).")
    units: Optional[int] = Field(None, ge=1, le=MAX_UNITS, description="Units in the job; blank skips the check.")
    limit: int = Field(BACKFILL_DEFAULT_PAGE, ge=1, le=BACKFILL_MAX_PAGE)
    offset: int = Field(0, ge=0)


class LaserNestPartsBackfillNest(UTCModel):
    """One nest awaiting a backfill, with what its stored PDF says. Advisory."""

    laser_nest_id: int
    document_id: int = Field(..., description="The stored PDF read. Send it back on commit (409 if it changed).")
    document_file_name: Optional[str] = None
    nest_name: str
    cnc_number: Optional[str] = None
    revision: Optional[str] = None
    planned_runs: Optional[int] = None
    work_order_id: int
    work_order_number: Optional[str] = None
    work_order_status: Optional[str] = None
    unit_number: Optional[str] = None
    can_commit: bool = Field(..., description="False when no parts table could be read (needs manual).")
    parts_table: NestPartsTablePreview


class LaserNestPartsBackfillPreviewResponse(UTCModel):
    nests: List[LaserNestPartsBackfillNest]
    total: int = Field(..., description="Nests awaiting a backfill under this filter (PDF visible to the caller).")
    limit: int
    offset: int
    quantity_warnings: List[str] = Field(default_factory=list)


class LaserNestPartsBackfillAcceptedRow(BaseModel):
    """A row the planner accepted: ``row_index`` as the preview showed it, and the part it cuts."""

    row_index: int = Field(..., ge=1, le=MAX_ROWS)
    part_id: int = Field(..., gt=0)


class LaserNestPartsBackfillCommitNest(BaseModel):
    laser_nest_id: int = Field(..., gt=0)
    document_id: int = Field(..., gt=0, description="The PDF the preview read (compare-and-swap).")
    unit_part_id: Optional[int] = Field(None, gt=0)
    units: Optional[int] = Field(None, ge=1, le=MAX_UNITS)
    accepted: List[LaserNestPartsBackfillAcceptedRow] = Field(default_factory=list, max_length=MAX_ROWS)
    ai_read_token: Optional[str] = Field(
        None,
        min_length=1,
        max_length=TOKEN_MAX_CHARS,
        description=(
            "PR 6d: the token from POST /laser-nests/{laser_nest_id}/parts/ai-read, for a nest whose stored PDF has "
            "no text layer. Its rows are stored as proposals (match_source 'ai'), never confirmed; send no "
            "accepted rows with it (400)."
        ),
    )

    @model_validator(mode="after")
    def _unique_rows(self) -> "LaserNestPartsBackfillCommitNest":
        seen: set[int] = set()
        for row in self.accepted:
            if row.row_index in seen:
                raise ValueError(f"nest {self.laser_nest_id}: row {row.row_index} is accepted twice")
            seen.add(row.row_index)
        return self


class LaserNestPartsBackfillCommitRequest(BaseModel):
    """Planner-accepted rows only. All or nothing: a refusal on any nest writes nothing."""

    nests: List[LaserNestPartsBackfillCommitNest] = Field(..., min_length=1, max_length=BACKFILL_MAX_COMMIT_NESTS)

    @model_validator(mode="after")
    def _unique_nests(self) -> "LaserNestPartsBackfillCommitRequest":
        seen: set[int] = set()
        for nest in self.nests:
            if nest.laser_nest_id in seen:
                raise ValueError(f"laser nest {nest.laser_nest_id} appears more than once")
            seen.add(nest.laser_nest_id)
        return self


class LaserNestPartsBackfillCommitNestResult(UTCModel):
    laser_nest_id: int
    rows_written: int
    confirmed: int
    proposed: int = Field(0, description="Rows stored as proposals (an AI read's exact find-number hits).")
    unmatched: int


class LaserNestPartsBackfillCommitResponse(UTCModel):
    nests: List[LaserNestPartsBackfillCommitNestResult]


class LaserNestPartsBackfillCommitUnitNest(BaseModel):
    """One nest to tag with an assembly only. ``unit_part_id`` is required."""

    laser_nest_id: int = Field(..., gt=0)
    document_id: int = Field(..., gt=0, description="The PDF the preview read (compare-and-swap).")
    unit_part_id: int = Field(..., gt=0, description="The assembly / unit this nest is cutting for.")
    units: Optional[int] = Field(None, ge=1, le=MAX_UNITS)


class LaserNestPartsBackfillCommitUnitRequest(BaseModel):
    """Tag the assembly on nests that have no parts rows yet. All or nothing."""

    nests: List[LaserNestPartsBackfillCommitUnitNest] = Field(..., min_length=1, max_length=BACKFILL_MAX_COMMIT_NESTS)

    @model_validator(mode="after")
    def _unique_nests(self) -> "LaserNestPartsBackfillCommitUnitRequest":
        seen: set[int] = set()
        for nest in self.nests:
            if nest.laser_nest_id in seen:
                raise ValueError(f"laser nest {nest.laser_nest_id} appears more than once")
            seen.add(nest.laser_nest_id)
        return self


class LaserNestPartsBackfillCommitUnitNestResult(UTCModel):
    laser_nest_id: int
    rows_written: int
    confirmed: int = 0
    proposed: int = 0
    unmatched: int
    unit_part_id: Optional[int] = None


class LaserNestPartsBackfillCommitUnitResponse(UTCModel):
    nests: List[LaserNestPartsBackfillCommitUnitNestResult]
