"""Response contract for ``GET /work-orders/due-dates`` (the read-only Due Dates views).

Date-only fields (``today``, ``due_date``, ``promise_date``, ``basis_date`` ...) are plain
``YYYY-MM-DD`` calendar dates in the company's time zone; datetimes serialize as UTC with a
trailing ``Z`` through ``UTCModel``. ``planned_start_date`` / ``planned_end_date`` /
``actual_start_date`` / ``actual_end_date`` are the company-local calendar days of the matching
datetimes -- computed by the same helper the ``at_risk`` rule uses, so a client places a bar on
these and never re-derives a day from the datetime in its own zone.
"""

from datetime import date, datetime
from typing import List, Literal, Optional

from app.models.work_order import WorkOrderStatus
from app.schemas.base import UTCModel

DueDateBasis = Literal["promise", "due", "ship"]
DueDateRisk = Literal["late", "at_risk", "on_track", "not_released", "complete"]


class DueDateCurrentOperation(UTCModel):
    """The lowest-sequence operation still to finish (not COMPLETE, not SKIPPED)."""

    operation_number: Optional[str] = None
    name: str
    work_center_name: Optional[str] = None


class DueDateRiskCounts(UTCModel):
    """How many returned rows (window + overdue carryover) fall in each risk class."""

    late: int = 0
    at_risk: int = 0
    on_track: int = 0
    not_released: int = 0
    complete: int = 0


class DueDateRow(UTCModel):
    id: int
    work_order_number: str
    unit_number: Optional[str] = None
    customer_name: Optional[str] = None
    customer_po: Optional[str] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    status: WorkOrderStatus
    priority: Optional[int] = None
    quantity_ordered: float
    quantity_complete: float = 0.0
    due_date: Optional[date] = None
    must_ship_by: Optional[date] = None
    promise_date: Optional[date] = None
    basis_date: date
    planned_start: Optional[datetime] = None
    planned_end: Optional[datetime] = None
    actual_start: Optional[datetime] = None
    actual_end: Optional[datetime] = None
    planned_start_date: Optional[date] = None
    planned_end_date: Optional[date] = None
    actual_start_date: Optional[date] = None
    actual_end_date: Optional[date] = None
    progress_percent: float = 0.0
    current_operation: Optional[DueDateCurrentOperation] = None
    risk: DueDateRisk
    days_late: int = 0
    is_overdue_carryover: bool = False


class WorkOrderDueDatesResponse(UTCModel):
    today: date
    start: date
    end: date
    basis: DueDateBasis
    truncated: bool = False
    counts: DueDateRiskCounts
    rows: List[DueDateRow]
