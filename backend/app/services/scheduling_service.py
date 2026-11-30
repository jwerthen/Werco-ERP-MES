"""
Constraint-Based Finite Capacity Scheduling Service

Schedules work order operations considering:
- Finite work center capacity
- Operation sequence dependencies
- Due dates and priorities
- Setup time optimization
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.cache import invalidate_work_centers_cache
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import WorkOrderBlocker, WorkOrderBlockerStatus
from app.services.material_readiness_service import (
    load_locked_material_readiness,
    material_start_date,
    validate_material_start,
)
from app.services.scheduling_projection import (
    _build_daily_load_for_work_center,
    _project_work_order_schedule,
    _projection_daily_load,
)
from app.services.work_order_state_service import (
    FINISHED_OPERATION_STATUSES,
    work_order_runs_operations_in_parallel,
)
from app.services.working_calendar_service import load_working_calendars, working_hours

logger = logging.getLogger(__name__)


@dataclass
class ScheduledSlot:
    """A scheduled time slot for an operation"""

    operation_id: int
    work_center_id: int
    start_date: date
    end_date: date
    hours_required: float
    priority: int
    due_date: date


@dataclass
class WorkCenterCapacity:
    """Work center capacity tracking"""

    work_center_id: int
    hours_per_day: float
    # Dict of date -> hours used
    daily_load: Dict[date, float]


class SchedulingService:
    """Constraint-based scheduling service.

    Tenant isolation: ``company_id`` is OPTIONAL for backward compatibility with
    completion-path callers that already pass tenant-scoped ``work_center_ids``
    (e.g. shop-floor / work-order op-completion). When ``company_id`` is set
    (the API entry points ``/run``, ``/auto-schedule``, ``/run-background`` and
    the per-tenant background job pass it), every WorkCenter / WorkOrderOperation
    / WorkOrder query is additionally filtered to that company so a run never
    schedules or overwrites another tenant's rows. When ``company_id`` is None,
    behavior is unchanged.
    """

    def __init__(self, db: Session, company_id: Optional[int] = None):
        self.db = db
        self.company_id = company_id
        self.capacity_map: Dict[int, WorkCenterCapacity] = {}
        self.calendars = {}
        self.materials = {}

    def run_scheduling(
        self,
        work_center_ids: List[int] = None,
        horizon_days: int = 90,
        optimize_setup: bool = False,
        work_order_ids: List[int] = None,
    ) -> Dict[str, any]:
        """
        Run constraint-based scheduling algorithm

        Args:
            work_center_ids: List of work centers to schedule (None = all)
            horizon_days: Scheduling horizon in days
            optimize_setup: Group similar parts to minimize setup changes
            work_order_ids: List of work orders to schedule (None = all)

        Returns:
            Dict with scheduling results
        """
        logger.info(f"Starting scheduling run: horizon={horizon_days} days, " f"optimize_setup={optimize_setup}")

        # Get all work centers
        work_centers = self._get_work_centers(work_center_ids)
        self._initialize_capacity(work_centers, horizon_days)

        # Get unscheduled operations
        operations = self._get_operations_to_schedule(work_center_ids, work_order_ids)

        if not operations:
            self.update_availability_rates(
                work_center_ids=[wc.id for wc in work_centers] or None, horizon_days=horizon_days
            )
            return {"scheduled_count": 0, "message": "No operations to schedule"}

        # Sort operations by priority and due date
        sorted_ops = self._prioritize_operations(operations, optimize_setup)

        # Allocate each material source once across this priority-ordered run.
        for company in sorted({op.company_id for op in sorted_ops}):
            orders = list({op.work_order_id: op.work_order for op in sorted_ops if op.company_id == company}.values())
            self.materials.update(
                load_locked_material_readiness(
                    self.db, company, orders, datetime.now(ZoneInfo("America/Chicago")).date()
                )
            )

        # Schedule operations
        scheduled = []
        conflicts = []

        for op in sorted_ops:
            result = self._schedule_operation(op, horizon_days)

            if result["success"]:
                scheduled.append(result)
            else:
                conflicts.append(
                    {
                        "operation_id": op.id,
                        "work_order": op.work_order.work_order_number,
                        "reason": result.get("reason", "Unknown"),
                    }
                )

        # Commit changes
        self.update_availability_rates(
            work_center_ids=[wc.id for wc in work_centers] or None, horizon_days=horizon_days, commit=False
        )
        self.db.commit()
        invalidate_work_centers_cache()

        logger.info(f"Scheduling complete: {len(scheduled)} scheduled, " f"{len(conflicts)} conflicts")

        return {
            "scheduled_count": len(scheduled),
            "conflict_count": len(conflicts),
            "scheduled_operations": scheduled,
            "conflicts": conflicts,
        }

    def _get_work_centers(self, work_center_ids: List[int] = None) -> List[WorkCenter]:
        """Get work centers for scheduling (tenant-scoped when company_id is set)"""
        query = self.db.query(WorkCenter).filter(WorkCenter.is_active == True)

        if self.company_id is not None:
            query = query.filter(WorkCenter.company_id == self.company_id)

        if work_center_ids:
            query = query.filter(WorkCenter.id.in_(work_center_ids))

        return query.all()

    def _initialize_capacity(self, work_centers: List[WorkCenter], horizon_days: int):
        """Initialize capacity tracking for work centers"""
        for company in {wc.company_id for wc in work_centers}:
            self.calendars.update(
                load_working_calendars(self.db, company, [wc.id for wc in work_centers if wc.company_id == company])
            )
        for wc in work_centers:
            self.capacity_map[wc.id] = WorkCenterCapacity(
                work_center_id=wc.id, hours_per_day=wc.capacity_hours_per_day or 8.0, daily_load={}  # Default 8 hours
            )

            # Load existing scheduled operations
            start_date = date.today()
            end_date = start_date + timedelta(days=horizon_days)

            op_query = self.db.query(WorkOrderOperation).filter(
                WorkOrderOperation.work_center_id == wc.id,
                WorkOrderOperation.scheduled_start != None,
                WorkOrderOperation.scheduled_start <= end_date,
                WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
            )
            if self.company_id is not None:
                op_query = op_query.filter(WorkOrderOperation.company_id == self.company_id)
            scheduled_ops = op_query.all()

            # Populate daily load from existing schedule
            if self.calendars.get(wc.id, {}).get("version", 0) > 0:
                self.capacity_map[wc.id].daily_load = _build_daily_load_for_work_center(
                    scheduled_ops, self.calendars, zero_estimate_hours=1
                )
            else:
                for op in scheduled_ops:
                    if op.scheduled_start.date() >= start_date:
                        self._add_to_capacity(
                            wc.id, op.scheduled_start, (op.setup_time_hours or 0) + (op.run_time_hours or 0)
                        )

    def _get_operations_to_schedule(
        self, work_center_ids: List[int] = None, work_order_ids: List[int] = None
    ) -> List[WorkOrderOperation]:
        """Get operations that need scheduling"""
        from sqlalchemy.orm import joinedload

        query = (
            self.db.query(WorkOrderOperation)
            .options(joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part))
            # Onclause pinned -- two FK paths to work_orders since migration 080.
            .join(WorkOrder, WorkOrderOperation.work_order_id == WorkOrder.id)
            .filter(
                WorkOrder.status.in_([WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS]),
                WorkOrderOperation.status.in_([OperationStatus.PENDING, OperationStatus.READY]),
                WorkOrderOperation.scheduled_start == None,  # Unscheduled
            )
        )
        if self.company_id is not None:
            query = query.filter(WorkOrder.company_id == self.company_id)
        open_blocker_subquery = select(WorkOrderBlocker.operation_id).where(
            WorkOrderBlocker.status.in_([WorkOrderBlockerStatus.OPEN.value, WorkOrderBlockerStatus.ACKNOWLEDGED.value]),
            WorkOrderBlocker.operation_id.isnot(None),
        )
        query = query.filter(WorkOrderOperation.id.notin_(open_blocker_subquery))

        if work_center_ids:
            query = query.filter(WorkOrderOperation.work_center_id.in_(work_center_ids))

        if work_order_ids:
            query = query.filter(WorkOrderOperation.work_order_id.in_(work_order_ids))

        return query.all()

    def _prioritize_operations(
        self, operations: List[WorkOrderOperation], optimize_setup: bool
    ) -> List[WorkOrderOperation]:
        """Sort operations by priority, due date, and optionally part grouping"""

        if optimize_setup:
            # Group by part for setup optimization
            operations.sort(
                key=lambda op: (
                    op.work_order.priority,  # 1 is highest priority
                    op.work_order.due_date or date.max,  # Earlier due date first
                    # Group same parts together. part_id is NULL on standalone
                    # laser-cutting nest WOs -- coalesce to 0 so the tuple sort
                    # never compares None with int (all part-less WOs group first).
                    op.work_order.part_id or 0,
                    op.sequence,  # Operation sequence
                )
            )
        else:
            # Standard priority + due date sorting
            operations.sort(key=lambda op: (op.work_order.priority, op.work_order.due_date or date.max, op.sequence))

        return operations

    def _schedule_operation(self, operation: WorkOrderOperation, horizon_days: int) -> Dict[str, any]:
        """
        Schedule a single operation

        Returns:
            Dict with success status and details
        """
        work_center_id = operation.work_center_id
        if not work_center_id or work_center_id not in self.capacity_map:
            return {"success": False, "reason": "No work center assigned or work center not active"}

        # Calculate hours needed
        hours_needed = (operation.setup_time_hours or 0) + (operation.run_time_hours or 0)
        if hours_needed <= 0:
            hours_needed = 1  # Minimum 1 hour

        # Check for predecessor operations (sequence dependencies)
        earliest_start = self._get_earliest_start_date(operation)
        materials = self.materials.get(operation.work_order_id)
        if materials:
            try:
                earliest_start = max(earliest_start, material_start_date(materials) or date.min)
            except HTTPException as error:
                return {"success": False, "reason": error.detail}

        if self.calendars.get(work_center_id, {}).get("version", 0) > 0:
            horizon = date.today() + timedelta(days=horizon_days)
            candidate = max(earliest_start, date.today())
            while candidate <= horizon:
                try:
                    projection = _project_work_order_schedule(
                        [operation],
                        operation,
                        candidate,
                        work_center_id,
                        False,
                        self.calendars,
                        minimum_hours=hours_needed,
                    )[0]
                except ValueError as error:
                    return {"success": False, "reason": str(error)}
                if projection["scheduled_end"] > horizon:
                    break
                load = _projection_daily_load(projection, self.calendars)
                capacity = self.capacity_map[work_center_id]
                if all(
                    capacity.daily_load.get(day, 0) + hours
                    <= working_hours(self.calendars, work_center_id, day) + 0.000001
                    for day, hours in load.items()
                ):
                    if materials:
                        try:
                            validate_material_start(materials, projection["scheduled_start"])
                        except HTTPException as error:
                            return {"success": False, "reason": error.detail}
                    operation.scheduled_start = projection["scheduled_start"]
                    operation.scheduled_end = projection["scheduled_end"]
                    for day, hours in load.items():
                        self._add_to_capacity(work_center_id, day, hours)
                    return {
                        "success": True,
                        "operation_id": operation.id,
                        "work_order": operation.work_order.work_order_number,
                        "operation": operation.operation_number,
                        "scheduled_start": operation.scheduled_start.isoformat(),
                        "scheduled_end": operation.scheduled_end.isoformat(),
                        "hours": hours_needed,
                    }
                candidate += timedelta(days=1)
            return {"success": False, "reason": f"No available working capacity in {horizon_days}-day horizon"}

        # Find available capacity
        scheduled_date = self._find_available_capacity(work_center_id, hours_needed, earliest_start, horizon_days)

        if not scheduled_date:
            return {"success": False, "reason": f"No available capacity in {horizon_days}-day horizon"}

        # Calculate end date
        capacity = self.capacity_map[work_center_id]
        days_needed = int(hours_needed / capacity.hours_per_day)
        if hours_needed % capacity.hours_per_day > 0:
            days_needed += 1

        end_date = scheduled_date + timedelta(days=max(0, days_needed - 1))

        # Update operation schedule
        if materials:
            try:
                validate_material_start(materials, scheduled_date)
            except HTTPException as error:
                return {"success": False, "reason": error.detail}
        operation.scheduled_start = scheduled_date
        operation.scheduled_end = end_date

        # Update capacity tracking
        self._add_to_capacity(work_center_id, scheduled_date, hours_needed)

        return {
            "success": True,
            "operation_id": operation.id,
            "work_order": operation.work_order.work_order_number,
            "operation": operation.operation_number,
            "scheduled_start": scheduled_date.isoformat(),
            "scheduled_end": end_date.isoformat(),
            "hours": hours_needed,
        }

    def _get_earliest_start_date(self, operation: WorkOrderOperation) -> date:
        """Get earliest possible start date considering dependencies.

        A sequenced routing chains: an operation's earliest start is the day after the
        previous-sequence operation's ``scheduled_end``. A PARALLEL work order (sequential
        operations OFF, 2026-11-30 -- read only through
        ``work_order_runs_operations_in_parallel``) has no predecessor dependency at all,
        so its earliest start is today; capacity at the operation's own work center still
        applies afterwards via ``_find_available_capacity``. Advisory only -- the
        scheduler gates nothing.
        """

        if work_order_runs_operations_in_parallel(self._operation_work_order(operation)):
            return date.today()

        # Check if there are predecessor operations in same work order
        if operation.sequence > 10:
            # Find previous operation (scoped to this tenant when company_id is set)
            prev_query = self.db.query(WorkOrderOperation).filter(
                WorkOrderOperation.work_order_id == operation.work_order_id,
                WorkOrderOperation.sequence < operation.sequence,
            )
            if self.company_id is not None:
                prev_query = prev_query.filter(WorkOrderOperation.company_id == self.company_id)
            prev_op = prev_query.order_by(WorkOrderOperation.sequence.desc()).first()

            if prev_op and prev_op.scheduled_end:
                prev_end = (
                    prev_op.scheduled_end.date()
                    if isinstance(prev_op.scheduled_end, datetime)
                    else prev_op.scheduled_end
                )
                return prev_end + timedelta(days=1)

        # Otherwise, earliest is today
        return date.today()

    def _operation_work_order(self, operation: WorkOrderOperation) -> Optional[WorkOrder]:
        """The operation's work order, tenant-scoped when it is not already loaded.

        ``_get_operations_to_schedule`` joins and filters the work order, so the
        relationship is normally already in the identity map; this only reads when it is
        not. ``None`` (unresolvable) makes the resolver fail open to parallel, exactly as
        every other caller of it does.
        """
        loaded = operation.__dict__.get("work_order")
        if loaded is not None:
            return loaded
        query = self.db.query(WorkOrder).filter(WorkOrder.id == operation.work_order_id)
        if self.company_id is not None:
            query = query.filter(WorkOrder.company_id == self.company_id)
        return query.first()

    def _find_available_capacity(
        self, work_center_id: int, hours_needed: float, earliest_start: date, horizon_days: int
    ) -> Optional[date]:
        """Find first available date with sufficient capacity"""

        capacity = self.capacity_map[work_center_id]
        end_date = date.today() + timedelta(days=horizon_days)

        if isinstance(earliest_start, datetime):
            earliest_start = earliest_start.date()
        current_date = max(earliest_start, date.today())

        while current_date <= end_date:
            # Skip weekends (optional - could be configurable)
            if current_date.weekday() >= 5:  # Saturday or Sunday
                current_date += timedelta(days=1)
                continue

            # Check available capacity for this date
            used_hours = capacity.daily_load.get(current_date, 0)
            available_hours = capacity.hours_per_day - used_hours

            if available_hours >= hours_needed:
                return current_date

            current_date += timedelta(days=1)

        return None

    def _add_to_capacity(self, work_center_id: int, scheduled_date: date, hours: float):
        """Add hours to work center capacity tracking"""
        capacity = self.capacity_map[work_center_id]

        if isinstance(scheduled_date, datetime):
            scheduled_date = scheduled_date.date()

        if scheduled_date not in capacity.daily_load:
            capacity.daily_load[scheduled_date] = 0

        capacity.daily_load[scheduled_date] += hours

    def _count_business_days(self, start_date: date, end_date: date) -> int:
        """Count business days (Mon-Fri) between two dates inclusive"""
        count = 0
        current = start_date

        while current <= end_date:
            if current.weekday() < 5:
                count += 1
            current += timedelta(days=1)

        return count

    def _get_scheduled_hours_by_work_center(
        self, start_date: date, end_date: date, work_center_ids: Optional[List[int]] = None
    ) -> Dict[int, float]:
        """Get total scheduled hours by work center for a date range"""
        hours_expr = func.coalesce(WorkOrderOperation.setup_time_hours, 0) + func.coalesce(
            WorkOrderOperation.run_time_hours, 0
        )

        query = self.db.query(
            WorkOrderOperation.work_center_id, func.coalesce(func.sum(hours_expr), 0).label("scheduled_hours")
        ).filter(
            WorkOrderOperation.scheduled_start != None,
            WorkOrderOperation.scheduled_start >= start_date,
            WorkOrderOperation.scheduled_start <= end_date,
            WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
        )

        if self.company_id is not None:
            query = query.filter(WorkOrderOperation.company_id == self.company_id)

        if work_center_ids:
            query = query.filter(WorkOrderOperation.work_center_id.in_(work_center_ids))

        results = query.group_by(WorkOrderOperation.work_center_id).all()

        return {wc_id: float(hours or 0) for wc_id, hours in results}

    def update_availability_rates(
        self, work_center_ids: Optional[List[int]] = None, horizon_days: int = 90, commit: bool = True
    ) -> Dict[int, float]:
        """Update work center availability rates based on scheduled load"""
        work_centers = self._get_work_centers(work_center_ids)
        if not work_centers:
            return {}

        start_date = date.today()
        end_date = start_date + timedelta(days=horizon_days)
        business_days = self._count_business_days(start_date, end_date)
        scheduled_hours = self._get_scheduled_hours_by_work_center(start_date, end_date, [wc.id for wc in work_centers])

        for company in {wc.company_id for wc in work_centers}:
            self.calendars.update(
                load_working_calendars(self.db, company, [wc.id for wc in work_centers if wc.company_id == company])
            )
        availability_rates = {}
        for wc in work_centers:
            available_hours = (wc.capacity_hours_per_day or 8.0) * business_days
            used_hours = scheduled_hours.get(wc.id, 0)
            if self.calendars.get(wc.id, {}).get("version", 0) > 0:
                available_hours = sum(
                    working_hours(self.calendars, wc.id, start_date + timedelta(days=i))
                    for i in range(horizon_days + 1)
                )
                ops = (
                    self.db.query(WorkOrderOperation)
                    .filter(
                        WorkOrderOperation.company_id == wc.company_id,
                        WorkOrderOperation.work_center_id == wc.id,
                        WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
                        WorkOrderOperation.scheduled_start.isnot(None),
                    )
                    .all()
                )
                used_hours = sum(
                    hours
                    for day, hours in _build_daily_load_for_work_center(ops, self.calendars).items()
                    if start_date <= day <= end_date
                )

            if available_hours <= 0:
                availability = 0.0
            else:
                availability = max(0.0, min(100.0, (1 - (used_hours / available_hours)) * 100))

            wc.availability_rate = round(availability, 1)
            availability_rates[wc.id] = wc.availability_rate

        if commit:
            self.db.commit()
            invalidate_work_centers_cache()

        return availability_rates

    def get_load_chart(self, work_center_id: int, start_date: date, end_date: date) -> List[Dict]:
        """
        Get work center load chart data

        Returns:
            List of daily load data points
        """
        capacity = self.capacity_map.get(work_center_id)
        if not capacity:
            # Initialize if not already done (tenant-scoped when company_id is set)
            wc_query = self.db.query(WorkCenter).filter(WorkCenter.id == work_center_id)
            if self.company_id is not None:
                wc_query = wc_query.filter(WorkCenter.company_id == self.company_id)
            wc = wc_query.first()
            if not wc:
                return []

            self._initialize_capacity([wc], (end_date - start_date).days)
            capacity = self.capacity_map[work_center_id]

        result = []
        current = start_date

        while current <= end_date:
            used_hours = capacity.daily_load.get(current, 0)
            hours = working_hours(self.calendars, work_center_id, current, capacity.hours_per_day)
            utilization_pct = (used_hours / hours * 100) if hours > 0 else 0

            result.append(
                {
                    "date": current.isoformat(),
                    "used_hours": used_hours,
                    "available_hours": hours,
                    "utilization_pct": round(utilization_pct, 1),
                }
            )

            current += timedelta(days=1)

        return result

    def detect_conflicts(self, work_center_id: int = None) -> List[Dict]:
        """
        Detect scheduling conflicts (over-capacity situations)

        Returns:
            List of conflict details
        """
        conflicts = []

        wc_ids = [work_center_id] if work_center_id else list(self.capacity_map.keys())

        for wc_id in wc_ids:
            capacity = self.capacity_map.get(wc_id)
            if not capacity:
                continue

            for date_key, used_hours in capacity.daily_load.items():
                hours = working_hours(self.calendars, wc_id, date_key, capacity.hours_per_day)
                if used_hours > hours:
                    conflicts.append(
                        {
                            "work_center_id": wc_id,
                            "date": date_key.isoformat(),
                            "used_hours": used_hours,
                            "capacity_hours": hours,
                            "overload_hours": used_hours - hours,
                            "utilization_pct": round(used_hours / hours * 100, 1) if hours else 0,
                        }
                    )

        return conflicts
