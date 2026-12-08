"""Read-only work-order due-date views (``GET /work-orders/due-dates``).

Feeds the Due Dates page's Calendar, Timeline and Due board: every work order whose chosen
date (``basis``) falls in an inclusive company-local window, plus -- when asked
(``include_overdue``) -- the CARRYOVER rows whose basis date is outside the window:

(a) every LATE work order (``late_work_order_clause(today)``) dated outside the window on
    EITHER side -- before it, or after it (a past month viewed after the fact, or ``basis=due``
    placing a job past the window while its must-ship-by has already gone by) -- so the Overdue
    count is complete whatever window is viewed; and
(b) every OPEN, not-complete work order (DRAFT / RELEASED / IN_PROGRESS / ON_HOLD) dated
    before the window, so a draft past its date, or a released job whose due date has passed
    while its must-ship-by has not, still reaches the board.

``is_overdue_carryover`` is true exactly when the basis date is outside the window.

PURE READ. Nothing here reconciles, writes, flushes, commits or audits: the rows are the
persisted state as stored. In particular this never calls the reconcile-on-read path
(``_reconcile_and_commit`` / ``reconcile_work_orders_from_completion_evidence``), so a GET of
this view can never promote, complete or demote an operation.

Risk is ONE server definition, judged on the PROMISE date (``must_ship_by`` when set, else
``due_date``) whatever ``basis`` places the row by:

1. ``complete``     -- COMPLETE or CLOSED;
2. ``not_released`` -- DRAFT;
3. ``late``         -- exactly ``late_work_order_clause(today)``, the same SQL predicate the
   ``wo.late`` summary and the Work Orders list's ``scope=late`` use (evaluated in the query,
   never re-derived here);
4. ``at_risk``      -- open (RELEASED / IN_PROGRESS / ON_HOLD), not late, and ON_HOLD or its
   planned end's company-local date is after the promise date;
5. ``on_track``     -- everything else.

The calendar DAY of every datetime the row carries (``planned_start_date`` ... ``actual_end_date``)
is computed here too, by ``_local_day`` -- the one helper the risk rule's planned-end date comes
from -- so the page draws a bar on exactly the day the risk rule judged, in the company's zone,
rather than re-deriving a day in the browser.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.time_utils import START_AFTER_END_DETAIL, to_local_date
from app.db.tenant_filter import tenant_query
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.company_time import company_today, company_zone
from app.services.work_order_browse_service import (
    EXCLUDED_TYPES,
    LATE_STATUSES,
    late_promise_date,
    late_work_order_clause,
)
from app.services.work_order_state_service import active_work_order_operations, work_order_operation_progress

# The widest window one request may ask for (end - start, in days). A quarter plus slack:
# enough for the Timeline's widest zoom, small enough that the bounded query stays cheap.
MAX_DUE_DATE_SPAN_DAYS = 120
# The most rows one response carries; ``truncated`` says when more matched.
DUE_DATE_ROW_LIMIT = 2000

SPAN_TOO_WIDE_DETAIL = f"Date range may span at most {MAX_DUE_DATE_SPAN_DAYS} days"

COMPLETE_STATUSES = (WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED)
# Open and not complete: what an earlier-dated row must be to be carried into the window.
OPEN_STATUSES = (
    WorkOrderStatus.DRAFT,
    WorkOrderStatus.RELEASED,
    WorkOrderStatus.IN_PROGRESS,
    WorkOrderStatus.ON_HOLD,
)
RISK_CLASSES = ("late", "at_risk", "on_track", "not_released", "complete")


def validate_due_date_window(start: date, end: date) -> None:
    """Raise ``ValueError`` (its message is the 422 detail) for a reversed or over-wide window."""
    if end < start:
        raise ValueError(START_AFTER_END_DETAIL)
    if (end - start).days > MAX_DUE_DATE_SPAN_DAYS:
        raise ValueError(SPAN_TOO_WIDE_DETAIL)


def basis_date_expr(basis: str) -> Any:
    """The SQL date a row is placed by: promise = ``COALESCE(must_ship_by, due_date)``."""
    if basis == "due":
        return WorkOrder.due_date
    if basis == "ship":
        return WorkOrder.must_ship_by
    if basis == "promise":
        return late_promise_date()
    raise ValueError(f"Unknown basis: {basis}")


def _basis_value(work_order: WorkOrder, basis: str) -> Optional[date]:
    if basis == "due":
        return work_order.due_date
    if basis == "ship":
        return work_order.must_ship_by
    return work_order.must_ship_by or work_order.due_date


def _local_day(value: Optional[datetime], zone: ZoneInfo) -> Optional[date]:
    """The company-local calendar day of a stored (naive-UTC) instant.

    The ONE conversion both the ``at_risk`` rule and the row's ``*_date`` fields use, so the
    day the page draws a bar on can never differ from the day the risk was judged on.
    """
    return to_local_date(value, zone)


def _planned_window(work_order: WorkOrder, operations: List[WorkOrderOperation]) -> Tuple[Any, Any]:
    """WO ``scheduled_start`` / ``scheduled_end``, else MIN / MAX of its live operations' schedule."""
    planned_start = work_order.scheduled_start
    if planned_start is None:
        starts = [op.scheduled_start for op in operations if op.scheduled_start is not None]
        planned_start = min(starts) if starts else None
    planned_end = work_order.scheduled_end
    if planned_end is None:
        ends = [op.scheduled_end for op in operations if op.scheduled_end is not None]
        planned_end = max(ends) if ends else None
    return planned_start, planned_end


def _current_operation(operations: List[WorkOrderOperation]) -> Optional[Dict[str, Any]]:
    """Lowest-sequence operation not COMPLETE. ``operations`` already excludes SKIPPED steps
    and cancelled-nest tombstones (``active_work_order_operations``)."""
    remaining = [op for op in operations if op.status != OperationStatus.COMPLETE]
    if not remaining:
        return None
    op = min(remaining, key=lambda row: (row.sequence if row.sequence is not None else 0, row.id or 0))
    return {
        "operation_number": op.operation_number,
        "name": op.name,
        "work_center_name": op.work_center.name if op.work_center is not None else None,
    }


def classify_risk(
    status: WorkOrderStatus,
    *,
    is_late: bool,
    promise_date: Optional[date],
    planned_end_local: Optional[date],
) -> str:
    """Risk class for one row. ``is_late`` must come from ``late_work_order_clause`` itself."""
    if status in COMPLETE_STATUSES:
        return "complete"
    if status == WorkOrderStatus.DRAFT:
        return "not_released"
    if is_late:
        return "late"
    if status in LATE_STATUSES and (
        status == WorkOrderStatus.ON_HOLD
        or (planned_end_local is not None and promise_date is not None and planned_end_local > promise_date)
    ):
        return "at_risk"
    return "on_track"


def get_work_order_due_dates(
    db: Session,
    company_id: int,
    *,
    start: date,
    end: date,
    basis: str = "promise",
    include_overdue: bool = True,
    include_complete: bool = True,
    customer: Optional[str] = None,
    hide_cots: bool = True,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Rows + risk counts for the Due Dates views. Read-only; see the module docstring.

    ``today`` is injectable for tests; it defaults to the company's wall-clock date.
    """
    validate_due_date_window(start, end)
    today = today or company_today(db, company_id)
    zone = company_zone(db, company_id)

    basis_col = basis_date_expr(basis)
    late_predicate = late_work_order_clause(today)
    in_window = and_(basis_col.isnot(None), basis_col >= start, basis_col <= end)
    if include_overdue:
        placed = or_(
            in_window,
            # (b) open, not complete, dated before the window (late ones included).
            and_(basis_col.isnot(None), basis_col < start, WorkOrder.status.in_(OPEN_STATUSES)),
            # (a) late and dated after the window -- the before-the-window half is in (b).
            and_(late_predicate, basis_col.isnot(None), basis_col > end),
        )
    else:
        placed = in_window

    # Invariant 1 (tenant_query) and invariant 3 (tenant_query does NOT filter is_deleted).
    query = (
        tenant_query(db, WorkOrder, company_id)
        .outerjoin(Part, and_(Part.id == WorkOrder.part_id, Part.company_id == company_id))
        .filter(WorkOrder.is_deleted.is_(False), WorkOrder.status != WorkOrderStatus.CANCELLED, placed)
    )
    if not include_complete:
        query = query.filter(WorkOrder.status.not_in(COMPLETE_STATUSES))
    if hide_cots:
        # Same rule as GET /work-orders/browse: hide bought / hardware / raw-material parts.
        query = query.filter(or_(Part.part_type.is_(None), Part.part_type.not_in(EXCLUDED_TYPES)))
    customer_key = (customer or "").strip().lower()
    if customer_key:
        # Exact match, case-insensitive (no wildcards: ``%`` / ``_`` are literal here).
        # Stored names are trimmed too, so a name saved with stray spaces still matches.
        query = query.filter(func.lower(func.trim(WorkOrder.customer_name)) == customer_key)

    is_late_col = case((late_predicate, True), else_=False).label("is_late")
    rows = (
        query.add_columns(is_late_col)
        .options(
            joinedload(WorkOrder.part.and_(Part.company_id == company_id)),
            # Defense in depth: the operations collection is tenant-scoped too, so an operation
            # row carrying another company's id can never feed progress or current_operation.
            selectinload(WorkOrder.operations.and_(WorkOrderOperation.company_id == company_id)).options(
                selectinload(WorkOrderOperation.laser_nest),
                selectinload(WorkOrderOperation.work_center.and_(WorkCenter.company_id == company_id)),
            ),
        )
        .order_by(
            basis_col.asc(),
            WorkOrder.priority.asc().nulls_last(),
            WorkOrder.work_order_number.asc(),
            WorkOrder.id.asc(),
        )
        .limit(DUE_DATE_ROW_LIMIT + 1)
        .all()
    )
    truncated = len(rows) > DUE_DATE_ROW_LIMIT
    rows = rows[:DUE_DATE_ROW_LIMIT]

    counts = {risk: 0 for risk in RISK_CLASSES}
    out: List[Dict[str, Any]] = []
    for work_order, is_late in rows:
        is_late = bool(is_late)
        basis_value = _basis_value(work_order, basis)
        if basis_value is None:  # unreachable through the SQL filter; never place an undated row
            continue
        promise = work_order.must_ship_by or work_order.due_date
        operations = active_work_order_operations(work_order)
        planned_start, planned_end = _planned_window(work_order, operations)
        planned_end_date = _local_day(planned_end, zone)
        risk = classify_risk(
            work_order.status,
            is_late=is_late,
            promise_date=promise,
            planned_end_local=planned_end_date,
        )
        counts[risk] += 1
        part = work_order.part
        out.append(
            {
                "id": work_order.id,
                "work_order_number": work_order.work_order_number,
                "unit_number": work_order.unit_number,
                "customer_name": work_order.customer_name,
                "customer_po": work_order.customer_po,
                "part_number": part.part_number if part is not None else None,
                "part_name": part.name if part is not None else None,
                "status": work_order.status,
                "priority": work_order.priority,
                "quantity_ordered": float(work_order.quantity_ordered or 0),
                "quantity_complete": float(work_order.quantity_complete or 0),
                "due_date": work_order.due_date,
                "must_ship_by": work_order.must_ship_by,
                "promise_date": promise,
                "basis_date": basis_value,
                "planned_start": planned_start,
                "planned_end": planned_end,
                "actual_start": work_order.actual_start,
                "actual_end": work_order.actual_end,
                "planned_start_date": _local_day(planned_start, zone),
                "planned_end_date": planned_end_date,
                "actual_start_date": _local_day(work_order.actual_start, zone),
                "actual_end_date": _local_day(work_order.actual_end, zone),
                "progress_percent": work_order_operation_progress(work_order)["operation_progress_percent"],
                "current_operation": _current_operation(operations),
                "risk": risk,
                "days_late": (today - promise).days if risk == "late" and promise is not None else 0,
                "is_overdue_carryover": basis_value < start or basis_value > end,
            }
        )

    return {
        "today": today,
        "start": start,
        "end": end,
        "basis": basis,
        "truncated": truncated,
        "counts": counts,
        "rows": out,
    }


__all__ = [
    "DUE_DATE_ROW_LIMIT",
    "MAX_DUE_DATE_SPAN_DAYS",
    "SPAN_TOO_WIDE_DETAIL",
    "classify_risk",
    "get_work_order_due_dates",
    "validate_due_date_window",
]
