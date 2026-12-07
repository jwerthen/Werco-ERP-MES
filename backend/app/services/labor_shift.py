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
    clock_out: Optional[datetime],
    calendar: ProductionCalendar,
    work_center_id: Optional[int],
) -> Optional[ShiftOccurrence]:
    """The shift occurrence a labor entry belongs to, or None. Anchored on the CLOCK-IN.

    ``clock_out`` is None for an OPEN entry. The answer for an open entry never depends on
    ``now``, so its shift end cannot move while it stays open.

    1. no shift running at ``clock_in`` -> the first shift at that work center starting
       within 60 minutes AFTER it (an early arrival), else None -- the caller applies the
       idle rule (``NO_SHIFT_IDLE_HOURS``), which covers overtime and weekend clock-ins;
    2. one shift running and no hand-off -> that shift. Only shifts running at the clock-in,
       or starting within 60 minutes after it AND before a running shift ends (a configured
       hand-off overlap), are candidates, so an entry never drifts onto an ADJACENT shift (a
       14:00 or 15:00 clock-in on a 07:00-15:30 day shift stays on it however long it stays
       open, even with a 15:30-24:00 second shift);
    3. in a hand-off (several candidates) -> the candidate the entry overlaps most, ties to
       the earlier start (the outgoing shift). A closed entry is measured over
       ``[clock_in, clock_out)``, the calendar's interval rule; an open one over
       ``[clock_in, latest candidate end)``, i.e. the shift with the most time left after
       the clock-in. So a 15:20 clock-in, ten minutes before a 15:30-24:00 shift starts and
       inside a 06:00-16:00 shift, belongs to the incoming shift from the moment it is made
       (an early arrival into the hand-off), and so does one made during the overlap.

    The one rule behind ``entry_shift_end`` / ``entry_shift_name``, used by the assessment,
    the floor prompts, the sweep and the learner alike.
    """
    if not calendar.has_shifts:
        return None
    horizon = clock_in + timedelta(minutes=EARLY_ARRIVAL_MINUTES)
    day = production_day(clock_in, calendar)
    upcoming = sorted(
        (
            occ
            for d in (day - timedelta(days=1), day, day + timedelta(days=1))
            for occ in shifts_for_day(d, calendar, work_center_id)
            if clock_in < occ.start_utc <= horizon
        ),
        key=lambda occ: (occ.start_utc, occ.end_utc),
    )
    running = shifts_at(clock_in, calendar, work_center_id)
    if not running:
        return upcoming[0] if upcoming else None
    latest_running_end = max(occ.end_utc for occ in running)
    candidates = list(running) + [occ for occ in upcoming if occ.start_utc < latest_running_end]
    if len(candidates) == 1:
        return candidates[0]
    if clock_out is not None:
        hi = max(clock_out, clock_in)
    else:
        hi = max(occ.end_utc for occ in candidates)
    best = candidates[0]  # earliest start first: the outgoing shift wins a tie
    best_overlap = _overlap(best, clock_in, hi)
    for occ in candidates[1:]:
        overlap = _overlap(occ, clock_in, hi)
        if overlap > best_overlap:
            best, best_overlap = occ, overlap
    return best


def _overlap(occ: ShiftOccurrence, lo: datetime, hi: datetime) -> timedelta:
    return max(timedelta(0), min(hi, occ.end_utc) - max(lo, occ.start_utc))


def entry_shift_end(
    clock_in: datetime,
    clock_out: Optional[datetime],
    calendar: ProductionCalendar,
    work_center_id: Optional[int],
) -> Optional[datetime]:
    """The end (naive UTC) of the shift a labor entry belongs to (:func:`entry_shift`), or None."""
    occurrence = entry_shift(clock_in, clock_out, calendar, work_center_id)
    return occurrence.end_utc if occurrence is not None else None


def entry_shift_name(
    clock_in: datetime,
    clock_out: Optional[datetime],
    calendar: ProductionCalendar,
    work_center_id: Optional[int],
) -> Optional[str]:
    """The name of the shift ``entry_shift_end`` used (for explanations), or None."""
    occurrence = entry_shift(clock_in, clock_out, calendar, work_center_id)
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
