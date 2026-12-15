"""Request / response contracts for changing the part a work order builds.

``POST /work-orders/{work_order_id}/change-part`` (one job, version-gated) and
``POST /work-orders/bulk-change-part`` (up to 500 jobs, all-or-nothing, with a ``dry_run``
preview). The rules live in ``app/services/work_order_part_change_service.py``.
"""

from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.base import UTCModel
from app.schemas.work_order import WorkOrderResponse, _clean_reason

MAX_BULK_PART_CHANGE = 500

PartChangeWarningCode = Literal[
    "uom_differs", "customer_differs", "no_active_bom", "operations_from_previous_part", "recorded_work_kept"
]

REBUILD_DESCRIPTION = (
    "Give the work order the new part's released routing. On a DRAFT the old steps are deleted and replaced; on a "
    "RELEASED job they are never deleted: each is skipped with the reason, and the new steps are appended after "
    "them. Default false: steps untouched."
)

RECORD_CORRECTION_DESCRIPTION = (
    "Record correction: the job already has recorded work (starts, pieces, labor, material) and the floor built "
    "the NEW part; only the part number on the record was wrong. Admin only. Keeps every step, count, time entry "
    "and ledger row as they are; cannot be combined with rebuild_operations."
)


class _PartChangeReasonBody(BaseModel):
    reason: str = Field(
        ...,
        max_length=2000,
        description="Why, in the person's own words (1-500 characters after trimming). Recorded on the required "
        "audit row of every changed work order.",
    )

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = _clean_reason(value, required=True)
        assert cleaned is not None  # required=True never returns None
        return cleaned


class WorkOrderChangePartRequest(_PartChangeReasonBody):
    """Body of ``POST /work-orders/{work_order_id}/change-part``."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(..., ge=0, description="The work order's current version (optimistic locking)")
    new_part_id: int = Field(..., gt=0, description="The part the work order should build instead")
    rebuild_operations: bool = Field(False, description=REBUILD_DESCRIPTION)
    correct_recorded_work: bool = Field(False, description=RECORD_CORRECTION_DESCRIPTION)


class WorkOrderBulkChangePartRequest(_PartChangeReasonBody):
    """Body of ``POST /work-orders/bulk-change-part``."""

    model_config = ConfigDict(extra="forbid")

    work_order_ids: List[Annotated[int, Field(gt=0)]] = Field(
        ...,
        min_length=1,
        max_length=MAX_BULK_PART_CHANGE,
        description="Work order ids, 1-500. Duplicates are ignored after the first; request order is kept.",
    )
    new_part_id: int = Field(..., gt=0, description="The part every listed work order should build instead")
    rebuild_operations: bool = Field(False, description=REBUILD_DESCRIPTION)
    correct_recorded_work: bool = Field(False, description=RECORD_CORRECTION_DESCRIPTION)
    dry_run: bool = Field(False, description="Report eligibility and warnings only; write nothing")


class PartChangeWarning(UTCModel):
    """Something the person should know before changing the part. Never blocks the change."""

    code: PartChangeWarningCode
    message: str


class WorkOrderChangePartResponse(UTCModel):
    """200 body of ``POST /work-orders/{work_order_id}/change-part``."""

    work_order: WorkOrderResponse
    old_part_id: int
    old_part_number: str
    new_part_id: int
    new_part_number: str
    old_bom_id: Optional[int] = None
    new_bom_id: Optional[int] = None
    operations_rebuilt: bool
    warnings: List[PartChangeWarning] = Field(default_factory=list)


class WorkOrderBulkChangePartResult(UTCModel):
    """One requested id's eligibility (and, on a committed run, outcome)."""

    work_order_id: int
    work_order_number: Optional[str] = Field(
        None, description="Null when the work order was not found (another company's, deleted, or absent)."
    )
    old_part_id: Optional[int] = Field(
        None,
        description="The part the work order built when it was judged (before the change, on a committed run too).",
    )
    old_part_number: Optional[str] = None
    eligible: bool
    blockers: List[str] = Field(default_factory=list)
    warnings: List[PartChangeWarning] = Field(default_factory=list)
    changed: bool = False


class WorkOrderBulkChangePartResponse(UTCModel):
    """200 body of ``POST /work-orders/bulk-change-part``."""

    dry_run: bool
    new_part_id: int
    new_part_number: str
    warnings: List[PartChangeWarning] = Field(
        default_factory=list, description="Warnings about the target part alone (e.g. no_active_bom)."
    )
    results: List[WorkOrderBulkChangePartResult]
    eligible_count: int
    blocked_count: int
    changed_count: int
