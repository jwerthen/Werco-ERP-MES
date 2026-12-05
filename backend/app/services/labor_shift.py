"""Which shift a labor entry belongs to, and which work centers run one job at a time (Labor AI).

``entry_shift_end`` is pure (a ``ProductionCalendar`` in, a naive-UTC instant out);
``single_job_work_center_ids`` reads the company's active work centers once.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, FrozenSet, Optional

from sqlalchemy.orm import Session

from app.models.work_center import WorkCenter
from app.services.production_calendar import (
    ProductionCalendar,
    ShiftOccurrence,
    production_day,
    shifts_at,
    shifts_for_day,
)
from app.services.work_center_type_service import get_work_center_group

# An entry with no shift: after this many hours with no activity it reads as forgotten.
NO_SHIFT_IDLE_HOURS = 4.0
# A clock-in up to this long before a shift starts belongs to that shift (early arrival).
EARLY_ARRIVAL_MINUTES = 60

LASER_GROUP = "LASER"


def entry_shift(
    clock_in: datetime,
    end_or_now: datetime,
    calendar: ProductionCalendar,
    work_center_id: Optional[int],
) -> Optional[ShiftOccurrence]:
    """The shift occurrence a labor entry belongs to, or None. Anchored on the CLOCK-IN.

    1. a shift running at ``clock_in`` -> that shift; when two overlap there, the one
       ``[clock_in, end_or_now)`` overlaps more (ties to the outgoing shift). Only shifts
       running at the clock-in are candidates, so an open entry can never drift onto the
       ADJACENT shift as ``now`` grows (a 14:00 clock-in on a 07:00-15:30 day shift stays on
       the day shift at 17:00, when a "most overlap" rule over the whole growing window had
       already moved it to the 15:30-24:00 second shift and hidden the forgotten clock);
    2. else the first shift at that work center starting within 60 minutes AFTER ``clock_in``
       (an early arrival);
    3. else None -- the caller applies the idle rule (``NO_SHIFT_IDLE_HOURS``), which covers
       overtime and weekend clock-ins even when shifts are configured.

    The one rule behind ``entry_shift_end`` / ``entry_shift_name``, used by the assessment,
    the floor prompts and the learner alike.
    """
    if not calendar.has_shifts:
        return None
    running = shifts_at(clock_in, calendar, work_center_id)
    if running:
        hi = max(end_or_now, clock_in)
        best = running[0]  # earliest start first: the outgoing shift wins a tie
        best_overlap = min(hi, best.end_utc) - clock_in
        for occ in running[1:]:
            overlap = min(hi, occ.end_utc) - clock_in
            if overlap > best_overlap:
                best, best_overlap = occ, overlap
        return best
    horizon = clock_in + timedelta(minutes=EARLY_ARRIVAL_MINUTES)
    day = production_day(clock_in, calendar)
    upcoming = [
        occ
        for d in (day - timedelta(days=1), day, day + timedelta(days=1))
        for occ in shifts_for_day(d, calendar, work_center_id)
        if clock_in <= occ.start_utc <= horizon
    ]
    if not upcoming:
        return None
    return min(upcoming, key=lambda occ: occ.start_utc)


def entry_shift_end(
    clock_in: datetime,
    end_or_now: datetime,
    calendar: ProductionCalendar,
    work_center_id: Optional[int],
) -> Optional[datetime]:
    """The end (naive UTC) of the shift a labor entry belongs to (:func:`entry_shift`), or None."""
    occurrence = entry_shift(clock_in, end_or_now, calendar, work_center_id)
    return occurrence.end_utc if occurrence is not None else None


def entry_shift_name(
    clock_in: datetime,
    end_or_now: datetime,
    calendar: ProductionCalendar,
    work_center_id: Optional[int],
) -> Optional[str]:
    """The name of the shift ``entry_shift_end`` used (for explanations), or None."""
    occurrence = entry_shift(clock_in, end_or_now, calendar, work_center_id)
    return occurrence.shift.name if occurrence is not None else None


def is_laser_work_center(work_center: Optional[WorkCenter]) -> bool:
    return work_center is not None and get_work_center_group(work_center) == LASER_GROUP


def single_job_work_center_ids(db: Session, company_id: int, settings: Any) -> FrozenSet[int]:
    """Work centers where clocking in to the next job ends the previous one.

    ``settings.single_job_work_center_ids`` when it is not None (an Admin's explicit list,
    possibly empty); otherwise every ACTIVE laser-group work center of the company. Concurrent
    check-ins elsewhere (weld, assembly) are a supported workflow, so the derived default is
    deliberately the laser group only.
    """
    explicit = getattr(settings, "single_job_work_center_ids", None)
    if explicit is not None:
        return frozenset(int(wc_id) for wc_id in explicit)
    work_centers = (
        db.query(WorkCenter)
        .filter(WorkCenter.company_id == company_id, WorkCenter.is_active.is_(True))
        .order_by(WorkCenter.id)
        .all()
    )
    return frozenset(wc.id for wc in work_centers if is_laser_work_center(wc))
