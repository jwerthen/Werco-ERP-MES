"""Labor Review: list time entries with review flags, and set a forgotten clock-out.

Two entry points behind ``/shop-floor/time-entries`` (``app/api/endpoints/shop_floor.py``):

* :func:`list_time_entries` -- the tenant-scoped, paged read behind ``GET
  /shop-floor/time-entries``. Entries are attributed to production days through the
  company's production calendar (``production_calendar_service.attribute_time_entries``,
  the same reader every floor report uses), filtered, flagged and paged in Python.
  Pure read: no audit row, no event, no write.
* :func:`set_clock_out` -- ``POST /shop-floor/time-entries/{id}/set-clock-out``. A
  supervisor, signed in to the app as themselves, sets ANOTHER person's clock-out on an
  UNAPPROVED entry to the time that person actually stopped, with a reason. It closes an
  open entry or corrects a closed one. It changes HOURS only -- never pieces, scrap,
  reasons, notes, the entry type or the source (owner decision D5 was not answered; this is
  the plan's recommended default, see the route docstring).

Stored hours. ``operation.actual_setup_hours`` / ``actual_run_hours`` and
``work_order.actual_hours`` are only ever RAISED by reconcile
(``completion_cost_service.rollup_labor_hours_from_evidence``), so a correction that
lowers an entry's duration must lower them explicitly here or the three figures disagree.
The verb applies the change in this entry's own hours (``delta``) to the bucket the entry
belongs to (SETUP -> setup, everything else -> run, the split clock-out uses) and to the
work order, under these rules:

* closing an OPEN entry adds its hours exactly as ``POST /shop-floor/clock-out`` would --
  except on a terminal work order, where clock-out never accrues (G6-A) and neither does
  this;
* correcting a CLOSED entry applies the delta only when the operation's stored bucket is
  explained by time entries (``work_order_state_service.operation_hours_source`` is
  ``time_entries`` AND the stored bucket is at least the closed-entry sum, so this entry's
  hours are in it). Hours that did not come from time entries (``manual``), or a bucket
  below its own evidence (some closed hours were never rolled up -- e.g. a clock-out
  against an already-terminal work order -- so it cannot be told whether this entry's
  were), are left alone, and the response and audit row say so;
* a correction never RAISES hours on a terminal work order;
* nothing goes below zero.

When the work order has a ``JobCost`` its TIME_ENTRY labor lines are regenerated
(``job_costing_service.recompute_from_time_entries``), and when the labor-cost rollup is on
and the work order is COMPLETE its stored ``actual_cost`` is recomputed. One REQUIRED audit
row records the old and new clock-out, duration and hours, and the reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Literal, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import required_audit
from app.core.time_utils import ensure_utc, to_utc_iso
from app.db.tenant_filter import tenant_query
from app.models.job_costing import JobCost
from app.models.time_entry import (
    BASELINE_EXCLUDED_SOURCES,
    TimeEntry,
    TimeEntryApprovalSource,
    TimeEntryClockOutSource,
    TimeEntryType,
)
from app.models.user import User, UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.schemas.labor_review import (
    HoursRederivation,
    LaborAiAssessmentOut,
    LaborAiStandardRef,
    LaborReviewEntry,
    LaborReviewListResponse,
    SetClockOutRequest,
    SetClockOutResponse,
)
from app.services.audit_service import AuditService
from app.services.completion_cost_service import compute_and_store_actual_cost
from app.services.job_costing_access_service import job_cost_query
from app.services.job_costing_access_service import snapshot as job_cost_snapshot
from app.services.job_costing_service import recompute_from_time_entries
from app.services.labor_cost_service import is_labor_cost_rollup_enabled
from app.services.production_calendar import (
    ProductionCalendar,
    current_production_day,
    entry_attribution,
    production_days_window_utc,
    shift_for,
)
from app.services.production_calendar_service import attribute_time_entries, load_production_calendar
from app.services.wallboard_service import LABOR_ENTRY_TYPES
from app.services.work_order_state_service import (
    TERMINAL_WO_STATUSES,
    operation_hours_source,
    operation_labor_evidence,
)

if TYPE_CHECKING:  # pragma: no cover
    from app.services.labor_ai_settings_service import LaborAiSettingsSnapshot
    from app.services.labor_ai_types import Assessment

# --------------------------------------------------------------------------------------
# Roles and thresholds
# --------------------------------------------------------------------------------------

# Who may read Labor Review and approve / unapprove labor: the existing approver set
# (shop_floor._TIME_ENTRY_APPROVAL_ROLES).
LABOR_REVIEW_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY]
# Who may set another person's clock-out (owner decision D5 unanswered; the plan's
# recommended default): Admin, Manager and Supervisor. Quality reviews and approves labor
# but does not rewrite it.
SET_CLOCK_OUT_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR]

# Review-flag thresholds (defaults chosen for this build, not owner decisions).
LONG_ENTRY_HOURS = 12.0
LONG_ZERO_PIECES_HOURS = 4.0
# Entry types that book pieces, for the zero-pieces flag (a SETUP or INSPECTION entry with
# no pieces is normal).
_PIECE_BEARING_TYPES = (TimeEntryType.RUN, TimeEntryType.REWORK)

DEFAULT_RANGE_DAYS = 7
# Labor AI views: with no dates, ``needs_you`` reads this many production days plus every open
# entry, and ``ready`` reads this many production days.
AI_VIEW_RANGE_DAYS = 14
MAX_RANGE_DAYS = 62
MAX_PAGE_SIZE = 200
# A clock-out up to this far ahead of the server clock is accepted (client clock skew).
FUTURE_SKEW = timedelta(minutes=2)
_EPS = 1e-6

# --------------------------------------------------------------------------------------
# Refusal texts (quoted by docs/API.md and docs/RBAC_PERMISSIONS.md)
# --------------------------------------------------------------------------------------

LABOR_JUDGMENT_API_TOKEN_DETAIL = (
    "Approving labor, clearing an approval and setting a clock-out are a person's judgment: an API token "
    "cannot do them. Sign in to the app."
)
LABOR_REVIEW_KIOSK_DETAIL = "Labor review is a desk workflow: it is not available from a kiosk Employee ID sign-in."
OWN_ENTRY_CLOCK_OUT_DETAIL = "You cannot set the clock-out on your own time entry"
APPROVED_ENTRY_CLOCK_OUT_DETAIL = "This time entry is approved. Clear its approval before correcting its clock-out."
OPEN_ENTRY_APPROVAL_DETAIL = "This time entry is still clocked in. Close the clock before approving it."
STALE_TIME_ENTRY_DETAIL = "This time entry was modified concurrently. Refresh and retry."
CLOCK_OUT_BEFORE_CLOCK_IN_DETAIL = "The clock-out must be after the entry's clock-in"
CLOCK_OUT_IN_FUTURE_DETAIL = "The clock-out cannot be in the future"
TIME_ENTRY_NOT_FOUND_DETAIL = "Time entry not found"
SET_CLOCK_OUT_AUDIT_DETAIL = "The audit record for this clock-out could not be saved; nothing was changed. Retry."
RANGE_TOO_LONG_DETAIL = f"A date range may cover at most {MAX_RANGE_DAYS} production days"
OWN_ENTRY_APPROVAL_DETAIL = "You cannot approve or unapprove your own time entry"
APPROVAL_AUDIT_DETAIL = "The audit record for this approval could not be saved; nothing was changed. Retry."
# Labor AI (owner ruling 2026-12-05). ``{time}`` is company-local ``h:mm AM``.
ENTRY_ALREADY_CLOSED_DETAIL = "This clock is already closed."
APPROVAL_REVOKED_DETAIL = "A person cleared this entry's approval, so Labor AI will not approve it again."
LABOR_AI_APPROVED_CLOCK_OUT_DETAIL = "Labor AI approved this entry at {time}. Clear the approval to correct it."
LABOR_AI_CLOSED_CLOCK_DETAIL = (
    "Labor AI closed this clock at {time}. Clock in again to report the rest, and ask a supervisor to correct the "
    "earlier time."
)
LABOR_AI_OWN_CLOSE_APPROVAL_DETAIL = "Labor AI closed this clock from an estimate, so a person approves it."
LABOR_AI_REVIEWER_APPROVAL_DETAIL = "This is a labor reviewer's own time, so another person approves it."
LABOR_AI_DELETED_WORK_ORDER_DETAIL = "This entry's work order was deleted, so a person reviews it."
# ``log_update`` stores the action upper-cased; rows written before that convention are lower-case.
UNAPPROVE_AUDIT_ACTIONS = ("time_entry_unapprove", "TIME_ENTRY_UNAPPROVE")
LABOR_AI_APPROVER_NAME = "Labor AI"


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------


def _naive_utc(value: datetime) -> datetime:
    """A datetime as naive UTC (the column convention); naive input is read as UTC."""
    aware = ensure_utc(value)
    assert aware is not None
    return aware.astimezone(timezone.utc).replace(tzinfo=None)


def _enum_value(value) -> Optional[str]:
    if value is None:
        return None
    return value.value if hasattr(value, "value") else str(value)


def _is_privileged(user: User) -> bool:
    return bool(getattr(user, "is_superuser", False)) or user.role == UserRole.PLATFORM_ADMIN


def viewer_may_set_clock_out(user: User) -> bool:
    return _is_privileged(user) or user.role in SET_CLOCK_OUT_ROLES


def _entry_end(entry: TimeEntry, now: datetime) -> datetime:
    return entry.clock_out if entry.clock_out is not None else now


def _elapsed_hours(entry: TimeEntry, now: datetime) -> float:
    if entry.clock_out is not None:
        if entry.duration_hours is not None:
            return float(entry.duration_hours)
        return max(0.0, (entry.clock_out - entry.clock_in).total_seconds() / 3600)
    return max(0.0, (now - entry.clock_in).total_seconds() / 3600)


def _bucket_for(entry: TimeEntry) -> str:
    """The operation hours bucket clock-out credits: SETUP -> setup, everything else -> run."""
    return "setup" if entry.entry_type == TimeEntryType.SETUP else "run"


# --------------------------------------------------------------------------------------
# Flags
# --------------------------------------------------------------------------------------


def _overlapping_ids(entries: Iterable[TimeEntry], now: datetime) -> set[int]:
    """Ids of labor entries that overlap another labor entry of the SAME person.

    Breaks and downtime entries are not labor and never count. Intervals are half-open
    ``[clock_in, clock_out or now)``.
    """
    by_user: Dict[int, List[TimeEntry]] = {}
    for entry in entries:
        if entry.entry_type is not None and entry.entry_type not in LABOR_ENTRY_TYPES:
            continue
        by_user.setdefault(entry.user_id, []).append(entry)
    flagged: set[int] = set()
    for rows in by_user.values():
        rows.sort(key=lambda e: (e.clock_in, e.id))
        latest: Optional[TimeEntry] = None
        latest_end: Optional[datetime] = None
        for entry in rows:
            end = _entry_end(entry, now)
            if latest is not None and latest_end is not None and entry.clock_in < latest_end:
                flagged.add(entry.id)
                flagged.add(latest.id)
            if latest_end is None or end > latest_end:
                latest, latest_end = entry, end
    return flagged


# Flags shown for context but never a problem on their own, so ``flagged_only`` ignores them.
# Owner ruling 2026-12-07: holding several clocks at once is routine (several laser nests on one
# laser, a fitter on four fit-up jobs), so an overlap alone does not make an entry "flagged".
# Owner ruling B (2026-12-07): an entry entered after the fact (source backfill / import) is no
# longer a person's job on that account alone either.
INFORMATIONAL_FLAGS = frozenset({"overlap", "backfill"})


def _flags_for(
    entry: TimeEntry,
    *,
    now: datetime,
    overlapping: set[int],
    started_shift_end: Optional[datetime],
) -> List[str]:
    flags: List[str] = []
    is_open = entry.clock_out is None
    elapsed = _elapsed_hours(entry, now)
    if is_open and started_shift_end is not None and now >= started_shift_end:
        flags.append("open_past_shift_end")
    if elapsed > LONG_ENTRY_HOURS:
        flags.append("long_entry")
    if entry.id in overlapping:
        flags.append("overlap")
    if is_open:
        operation = entry.operation
        work_order = entry.work_order
        if (operation is not None and operation.status == OperationStatus.COMPLETE) or (
            work_order is not None and work_order.status in TERMINAL_WO_STATUSES
        ):
            flags.append("open_on_closed_work")
    if (
        not is_open
        and entry.entry_type in _PIECE_BEARING_TYPES
        and elapsed >= LONG_ZERO_PIECES_HOURS
        and float(entry.quantity_produced or 0) <= 0
        and float(entry.quantity_scrapped or 0) <= 0
    ):
        flags.append("long_zero_pieces")
    if entry.source in BASELINE_EXCLUDED_SOURCES:
        flags.append("backfill")
    return flags


def _started_shift(entry: TimeEntry, calendar: ProductionCalendar):
    if not calendar.has_shifts:
        return None
    return shift_for(entry.clock_in, calendar, entry.work_center_id)


def _row(
    entry: TimeEntry,
    *,
    viewer: User,
    now: datetime,
    calendar: ProductionCalendar,
    overlapping: set[int],
    production_day: date,
    attributed_shift_name: Optional[str],
    approver_names: Dict[int, str],
    labor_ai: Optional[LaborAiAssessmentOut] = None,
    backfill_signal: Optional[str] = None,
) -> LaborReviewEntry:
    started = _started_shift(entry, calendar)
    started_end = started.end_utc if started is not None and started.end_utc > entry.clock_in else None
    flags = _flags_for(entry, now=now, overlapping=overlapping, started_shift_end=started_end)
    own = entry.user_id == viewer.id
    is_open = entry.clock_out is None
    user = entry.user
    operation = entry.operation
    work_order = entry.work_order
    return LaborReviewEntry(
        id=entry.id,
        version=int(entry.version or 1),
        user_id=entry.user_id,
        employee_name=user.full_name if user is not None else None,
        employee_id=user.employee_id if user is not None else None,
        work_order_id=entry.work_order_id,
        work_order_number=work_order.work_order_number if work_order is not None else None,
        work_order_status=_enum_value(work_order.status) if work_order is not None else None,
        operation_id=entry.operation_id,
        operation_number=operation.operation_number if operation is not None else None,
        operation_name=operation.name if operation is not None else None,
        operation_status=_enum_value(operation.status) if operation is not None else None,
        work_center_id=entry.work_center_id,
        work_center_name=entry.work_center.name if entry.work_center is not None else None,
        entry_type=_enum_value(entry.entry_type),
        source=entry.source,
        clock_in=entry.clock_in,
        clock_out=entry.clock_out,
        duration_hours=entry.duration_hours,
        elapsed_hours=round(_elapsed_hours(entry, now), 4),
        is_open=is_open,
        quantity_produced=float(entry.quantity_produced or 0),
        quantity_scrapped=float(entry.quantity_scrapped or 0),
        approved=entry.approved,
        approved_by=entry.approved_by,
        approved_by_name=(
            LABOR_AI_APPROVER_NAME
            if entry.approval_source == TimeEntryApprovalSource.LABOR_AI.value
            else (approver_names.get(entry.approved_by) if entry.approved_by is not None else None)
        ),
        production_day=production_day,
        shift_name=attributed_shift_name,
        shift_end=started_end,
        flags=flags,  # type: ignore[arg-type]
        can_approve=(not own) and (not is_open) and entry.approved is None,
        can_unapprove=(not own) and entry.approved is not None,
        can_set_clock_out=(not own) and entry.approved is None and viewer_may_set_clock_out(viewer),
        clock_out_source=entry.clock_out_source,
        approval_source=entry.approval_source,
        still_working_confirmed_at=entry.still_working_confirmed_at,
        operator_stopped_confirmed_at=entry.operator_stopped_confirmed_at,
        labor_ai=labor_ai,
        backfill_detected=backfill_signal is not None,
        backfill_signal=backfill_signal,  # type: ignore[arg-type]
    )


def _backfill_signals(
    db: Session, company_id: int, entries: List[TimeEntry], assessments: Dict[int, "Assessment"]
) -> Dict[int, str]:
    """``entry id -> backfill signal`` (ruling B; derived on read, never stored).

    The laser and quick-chain signals for every closed row; the relative signal ("far below the
    learned band") arrives through the assessment of an unapproved row, which holds the standards.
    """
    from app.services.labor_backfill import detect_backfill_entries

    signals = detect_backfill_entries(db, company_id, entries)
    for entry_id, assessment in assessments.items():
        if entry_id not in signals and "backfill_detected" in (assessment.reasons or ()):
            signal = (assessment.evidence or {}).get("backfill_signal")
            if signal:
                signals[entry_id] = str(signal)
    return signals


def assessment_out(
    assessment: Optional["Assessment"], entry: TimeEntry, settings: "LaborAiSettingsSnapshot"
) -> Optional[LaborAiAssessmentOut]:
    """An assessment as the Labor Review row carries it (null when there is none)."""
    if assessment is None:
        return None
    from app.services.labor_ai_assessment_service import effective_verdict

    effective = effective_verdict(assessment, settings)
    standard = assessment.standard
    will_act = (effective == "auto_closable" and settings.auto_close) or (
        effective == "auto_approvable" and settings.auto_approve
    )
    return LaborAiAssessmentOut(
        verdict=assessment.verdict,
        effective_verdict=effective,
        reasons=list(assessment.reasons),
        explanation=assessment.explanation,
        confidence=round(float(assessment.confidence or 0.0), 4),
        suggested_clock_out=assessment.suggested_clock_out,
        suggestion_action=assessment.suggestion_action,
        one_click=assessment.one_click,
        anchor=assessment.anchor,
        lower_bound=assessment.lower_bound,
        upper_bound=assessment.upper_bound,
        expected_hours=round(assessment.expected_hours, 4) if assessment.expected_hours is not None else None,
        standard=(
            LaborAiStandardRef(
                key_kind=standard.key_kind,
                label=standard.label,
                unit=standard.unit,
                n_jobs=standard.n_jobs,
                hours_per_unit=standard.hours_per_unit,
                band_low_per_unit=standard.band_low_per_unit,
                band_high_per_unit=standard.band_high_per_unit,
            )
            if standard is not None
            else None
        ),
        action_due_at=assessment.action_due_at,
        will_act_automatically=bool(will_act),
        closed_by_labor_ai=entry.clock_out_source == TimeEntryClockOutSource.LABOR_AI.value,
        approved_by_labor_ai=entry.approval_source == TimeEntryApprovalSource.LABOR_AI.value,
    )


def _labor_ai_context(db: Session, company_id: int, now: datetime):
    """Settings + bookkeeping for the list's Labor AI fields (pure reads)."""
    from app.services.labor_ai_settings_service import get_settings
    from app.services.labor_ai_state_service import get_state, sweep_is_stale

    settings = get_settings(db, company_id)
    return settings, sweep_is_stale(get_state(db, company_id), now)


def _assess(
    db: Session,
    company_id: int,
    entries: List[TimeEntry],
    *,
    now: datetime,
    settings: "LaborAiSettingsSnapshot",
    calendar: ProductionCalendar,
) -> Dict[int, "Assessment"]:
    if not settings.enabled or not entries:
        return {}
    from app.services.labor_ai_assessment_service import assess_entries

    return assess_entries(db, company_id, entries, now=now, settings=settings, calendar=calendar, mode="full")


# --------------------------------------------------------------------------------------
# The list read
# --------------------------------------------------------------------------------------


def _resolve_range(
    calendar: ProductionCalendar,
    start_date: Optional[date],
    end_date: Optional[date],
    status: Optional[str],
    now: datetime,
    view: Optional[str] = None,
) -> Tuple[Optional[date], Optional[date]]:
    """The production-day range to read; ``(None, None)`` = every OPEN entry, whenever it started.

    No dates: the last ``DEFAULT_RANGE_DAYS`` production days ending today -- except with
    ``status=open``, which reads every open entry (a clock forgotten a week ago is exactly
    what the page exists to find). One date: the other defaults (start -> through today;
    end -> the ``DEFAULT_RANGE_DAYS`` ending there).
    """
    if start_date is None and end_date is None:
        if status == "open":
            return None, None
        end_date = current_production_day(calendar, now)
        if view in ("needs_you", "ready"):
            return end_date - timedelta(days=AI_VIEW_RANGE_DAYS - 1), end_date
        return end_date - timedelta(days=DEFAULT_RANGE_DAYS - 1), end_date
    if start_date is None:
        assert end_date is not None
        start_date = end_date - timedelta(days=DEFAULT_RANGE_DAYS - 1)
    if end_date is None:
        end_date = max(start_date, current_production_day(calendar, now))
    try:
        production_days_window_utc(start_date, end_date, calendar)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if (end_date - start_date).days + 1 > MAX_RANGE_DAYS:
        raise HTTPException(status_code=422, detail=RANGE_TOO_LONG_DETAIL)
    return start_date, end_date


def _base_query(db: Session, company_id: int):
    return tenant_query(db, TimeEntry, company_id).options(
        joinedload(TimeEntry.user),
        joinedload(TimeEntry.work_order),
        joinedload(TimeEntry.operation),
        joinedload(TimeEntry.work_center),
    )


def _approver_names(db: Session, company_id: int, approver_ids: set) -> Dict[int, str]:
    """Names of the approvers: this company's users, plus a platform admin or superuser who
    approved while switched into it (their home company differs) -- the same widening the
    job-cost creator join uses (``job_costing_access_service.cost_entry_query``)."""
    if not approver_ids:
        return {}
    approvers = (
        db.query(User)
        .filter(
            User.id.in_(approver_ids),
            or_(User.company_id == company_id, User.role == UserRole.PLATFORM_ADMIN, User.is_superuser.is_(True)),
        )
        .all()
    )
    return {approver.id: approver.full_name for approver in approvers}


def _attributed(
    db: Session,
    company_id: int,
    calendar: ProductionCalendar,
    first_day: Optional[date],
    last_day: Optional[date],
    now: datetime,
) -> List[Tuple[TimeEntry, date, Optional[str]]]:
    """Every entry of the range with its production day and shift name (open entries run to now)."""
    if first_day is None or last_day is None:
        rows = _base_query(db, company_id).filter(TimeEntry.clock_out.is_(None)).all()
        result = []
        for entry in rows:
            day, occ = entry_attribution(entry.clock_in, None, calendar, entry.work_center_id, now=now)
            result.append((entry, day, occ.shift.name if occ is not None else None))
        return result
    attributed = attribute_time_entries(
        _base_query(db, company_id),
        calendar,
        first_day,
        last_day,
        clock_in_column=TimeEntry.clock_in,
        clock_out_column=TimeEntry.clock_out,
        now=now,
    )
    return [(entry, day, occ.shift.name if occ is not None else None) for entry, day, occ in attributed]


def list_time_entries(
    db: Session,
    company_id: int,
    viewer: User,
    *,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    user_id: Optional[int] = None,
    work_center_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    status: Optional[str] = None,
    approved: Optional[bool] = None,
    flag: Optional[str] = None,
    flagged_only: bool = False,
    page: int = 1,
    page_size: int = 50,
    now: Optional[datetime] = None,
    view: Optional[str] = None,
    ai_verdict: Optional[str] = None,
    labor_ai: Optional[str] = None,
) -> LaborReviewListResponse:
    """The Labor Review page's read. Tenant-scoped; pure (writes nothing).

    Labor AI (migration 137): every unapproved labor row carries ``labor_ai`` (its assessment,
    computed on read). ``view=needs_you`` keeps rows whose EFFECTIVE verdict is ``needs_review``
    and, with no dates, reads the last 14 production days plus every open entry; ``view=ready``
    keeps effective ``auto_approvable`` rows over 14 days. ``ai_verdict`` narrows to one
    effective verdict; ``labor_ai=closed|approved`` to the entries Labor AI closed / approved.
    ``ai_counts`` is counted before the view / verdict / flag narrowing.
    """
    now = _naive_utc(now) if now is not None else datetime.utcnow()
    calendar = load_production_calendar(db, company_id)
    first_day, last_day = _resolve_range(calendar, start_date, end_date, status, now, view)

    attributed = _attributed(db, company_id, calendar, first_day, last_day, now)
    if view == "needs_you" and start_date is None and end_date is None and first_day is not None:
        # needs_you with no dates: the window plus EVERY open entry, whenever it started.
        seen = {entry.id for entry, _d, _s in attributed}
        for extra in _attributed(db, company_id, calendar, None, None, now):
            if extra[0].id not in seen:
                attributed.append(extra)
    # Overlaps are judged over the whole range (every person), before the filters narrow it,
    # so filtering to one work center still flags an entry that overlaps the same person's
    # entry at another.
    overlapping = _overlapping_ids((entry for entry, _day, _shift in attributed), now)

    approver_ids = {entry.approved_by for entry, _d, _s in attributed if entry.approved_by is not None}
    approver_names = _approver_names(db, company_id, approver_ids)

    settings, sweep_stale = _labor_ai_context(db, company_id, now)
    kept: List[Tuple[TimeEntry, date, Optional[str]]] = []
    for entry, day, shift_name in attributed:
        if user_id is not None and entry.user_id != user_id:
            continue
        if work_center_id is not None and entry.work_center_id != work_center_id:
            continue
        if work_order_id is not None and entry.work_order_id != work_order_id:
            continue
        if status == "open" and entry.clock_out is not None:
            continue
        if status == "closed" and entry.clock_out is None:
            continue
        if approved is True and entry.approved is None:
            continue
        if approved is False and entry.approved is not None:
            continue
        if labor_ai == "closed" and entry.clock_out_source != TimeEntryClockOutSource.LABOR_AI.value:
            continue
        if labor_ai == "approved" and entry.approval_source != TimeEntryApprovalSource.LABOR_AI.value:
            continue
        kept.append((entry, day, shift_name))

    assessments = _assess(
        db,
        company_id,
        [entry for entry, _d, _s in kept if entry.approved is None],
        now=now,
        settings=settings,
        calendar=calendar,
    )
    backfill = _backfill_signals(db, company_id, [entry for entry, _d, _s in kept], assessments)
    rows: List[LaborReviewEntry] = []
    for entry, day, shift_name in kept:
        rows.append(
            _row(
                entry,
                viewer=viewer,
                now=now,
                calendar=calendar,
                overlapping=overlapping,
                production_day=day,
                attributed_shift_name=shift_name,
                approver_names=approver_names,
                labor_ai=assessment_out(assessments.get(entry.id), entry, settings) if settings.enabled else None,
                backfill_signal=backfill.get(entry.id),
            )
        )
    ai_counts: Dict[str, int] = {}
    for row in rows:
        if row.labor_ai is not None:
            ai_counts[row.labor_ai.effective_verdict] = ai_counts.get(row.labor_ai.effective_verdict, 0) + 1
    if view == "needs_you":
        rows = [row for row in rows if row.labor_ai is not None and row.labor_ai.effective_verdict == "needs_review"]
    elif view == "ready":
        rows = [row for row in rows if row.labor_ai is not None and row.labor_ai.effective_verdict == "auto_approvable"]
    if ai_verdict is not None:
        rows = [row for row in rows if row.labor_ai is not None and row.labor_ai.effective_verdict == ai_verdict]
    # Chip counts are per-flag totals over the other filters, counted BEFORE the flag filters
    # narrow the rows, so clicking one chip does not turn every other chip into "both flags".
    flag_counts: Dict[str, int] = {}
    for row in rows:
        for value in row.flags:
            flag_counts[value] = flag_counts.get(value, 0) + 1

    if flag is not None:
        rows = [row for row in rows if flag in row.flags]
    if flagged_only:
        rows = [row for row in rows if any(value not in INFORMATIONAL_FLAGS for value in row.flags)]

    # Newest first; ties by id so paging is stable.
    rows.sort(key=lambda row: (_naive_utc(row.clock_in), row.id), reverse=True)
    page = max(1, page)
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    offset = (page - 1) * page_size
    items = rows[offset : offset + page_size]
    return LaborReviewListResponse(
        items=items,
        total=len(rows),
        page=page,
        page_size=page_size,
        has_next=offset + page_size < len(rows),
        start_date=first_day,
        end_date=last_day,
        flag_counts=flag_counts,
        long_entry_hours=LONG_ENTRY_HOURS,
        long_zero_pieces_hours=LONG_ZERO_PIECES_HOURS,
        ai_counts=ai_counts,
        labor_ai_enabled=settings.enabled,
        labor_ai_auto_approve=settings.auto_approve,
        labor_ai_auto_close=settings.auto_close,
        labor_ai_sweep_stale=sweep_stale,
    )


def entry_row(db: Session, company_id: int, viewer: User, entry: TimeEntry, *, now: Optional[datetime] = None):
    """One entry in the list's shape (the set-clock-out response)."""
    now = _naive_utc(now) if now is not None else datetime.utcnow()
    calendar = load_production_calendar(db, company_id)
    day, occ = entry_attribution(entry.clock_in, entry.clock_out, calendar, entry.work_center_id, now=now)
    siblings = (
        tenant_query(db, TimeEntry, company_id)
        .filter(
            TimeEntry.user_id == entry.user_id,
            TimeEntry.clock_in < _entry_end(entry, now),
            or_(TimeEntry.clock_out.is_(None), TimeEntry.clock_out > entry.clock_in),
        )
        .all()
    )
    overlapping = _overlapping_ids(siblings, now)
    approver_names = _approver_names(db, company_id, {entry.approved_by} if entry.approved_by is not None else set())
    settings, _stale = _labor_ai_context(db, company_id, now)
    labor_ai_out: Optional[LaborAiAssessmentOut] = None
    assessed: Dict[int, "Assessment"] = {}
    if settings.enabled and entry.approved is None:
        assessed = _assess(db, company_id, [entry], now=now, settings=settings, calendar=calendar)
        labor_ai_out = assessment_out(assessed.get(entry.id), entry, settings)
    backfill = _backfill_signals(db, company_id, [entry], assessed)
    return _row(
        entry,
        viewer=viewer,
        now=now,
        calendar=calendar,
        overlapping=overlapping,
        production_day=day,
        attributed_shift_name=occ.shift.name if occ is not None else None,
        approver_names=approver_names,
        labor_ai=labor_ai_out,
        backfill_signal=backfill.get(entry.id),
    )


# --------------------------------------------------------------------------------------
# The two labor writers: ONE clock-out writer and ONE approval writer, for people AND Labor AI
# --------------------------------------------------------------------------------------
#
# Owner ruling 2026-12-05 #1 lets Labor AI (a system actor, never a credential) approve a closed
# entry and close a forgotten open one. It does both through exactly these two functions, the
# same code a person's verb runs, so the hours re-derivation, the job-cost rebuild and the
# audit evidence can never drift between a person's close and Labor AI's. ``LaborActor`` says
# who is acting; a ``ledger`` hook runs UNDER the row locks, after the locked re-check and
# before the JobCost lock and the audit rows, so the lock order is always
#   (settings FOR SHARE) -> operation -> work order -> entry -> decision -> JobCost -> audit.


class LaborAiLockBusy(Exception):
    """A row Labor AI needs is locked by someone else: skip it. A person holding the row always wins."""


@dataclass(frozen=True)
class LaborActor:
    """Who is writing a labor record: a person (``user``), or Labor AI (no user, no credential)."""

    kind: Literal["person", "labor_ai"]
    user: Optional[User] = None

    @classmethod
    def person(cls, user: User) -> "LaborActor":
        return cls(kind="person", user=user)

    @classmethod
    def labor_ai(cls) -> "LaborActor":
        return cls(kind="labor_ai", user=None)

    @property
    def user_id(self) -> Optional[int]:
        return self.user.id if self.user is not None else None

    @property
    def is_labor_ai(self) -> bool:
        return self.kind == "labor_ai"


LedgerHook = Callable[[TimeEntry], None]


@dataclass
class ClockOutOutcome:
    """What :func:`apply_clock_out` did (the person route builds its response from this)."""

    entry: TimeEntry
    changed: bool
    previous_clock_out: Optional[datetime]
    previous_duration_hours: Optional[float]
    hours: Optional[HoursRederivation] = None


@dataclass
class _HoursPlan:
    applied: bool
    skipped_reason: Optional[str]
    operation_hours_before: Optional[float] = None
    operation_hours_after: Optional[float] = None
    work_order_hours_before: Optional[float] = None
    work_order_hours_after: Optional[float] = None


def _plan_hours(
    db: Session,
    company_id: int,
    entry: TimeEntry,
    operation: Optional[WorkOrderOperation],
    work_order: Optional[WorkOrder],
    *,
    was_open: bool,
    delta: float,
) -> _HoursPlan:
    """Decide (and return) the stored-hours change; reads evidence BEFORE the entry is mutated."""
    if work_order is None:
        return _HoursPlan(applied=False, skipped_reason="no_work_order")
    terminal = work_order.status in TERMINAL_WO_STATUSES
    wo_before = float(work_order.actual_hours or 0)
    bucket = _bucket_for(entry)

    if was_open and terminal:
        # clock-out never accrues onto a terminal work order (G6-A); nor does this.
        return _HoursPlan(applied=False, skipped_reason="terminal_work_order", work_order_hours_before=wo_before)
    if terminal and delta > 0:
        return _HoursPlan(applied=False, skipped_reason="terminal_work_order", work_order_hours_before=wo_before)
    if abs(delta) <= _EPS:
        return _HoursPlan(applied=False, skipped_reason="no_change", work_order_hours_before=wo_before)

    op_before: Optional[float] = None
    if operation is not None:
        op_before = float((operation.actual_setup_hours if bucket == "setup" else operation.actual_run_hours) or 0)
        if not was_open:
            evidence = operation_labor_evidence(db, company_id, [operation.id]).get(operation.id)
            source = operation_hours_source(operation, evidence)
            if source != "time_entries":
                return _HoursPlan(
                    applied=False,
                    skipped_reason=f"operation_hours_{source}",
                    operation_hours_before=op_before,
                    work_order_hours_before=wo_before,
                )
            evidence_bucket = 0.0
            if evidence is not None:
                evidence_bucket = evidence.closed_setup_hours if bucket == "setup" else evidence.closed_run_hours
            if op_before + _EPS < evidence_bucket:
                return _HoursPlan(
                    applied=False,
                    skipped_reason="operation_hours_below_evidence",
                    operation_hours_before=op_before,
                    work_order_hours_before=wo_before,
                )
        op_after = max(0.0, op_before + delta)
        applied_delta = op_after - op_before
        return _HoursPlan(
            applied=True,
            skipped_reason=None,
            operation_hours_before=op_before,
            operation_hours_after=op_after,
            work_order_hours_before=wo_before,
            work_order_hours_after=max(0.0, wo_before + applied_delta),
        )
    return _HoursPlan(
        applied=True,
        skipped_reason=None,
        work_order_hours_before=wo_before,
        work_order_hours_after=max(0.0, wo_before + delta),
    )


def _load_entry(
    db: Session, company_id: int, time_entry_id: int, *, lock: bool = False, skip_locked: bool = False
) -> Optional[TimeEntry]:
    query = tenant_query(db, TimeEntry, company_id).filter(TimeEntry.id == time_entry_id)
    if lock:
        query = query.populate_existing().with_for_update(skip_locked=skip_locked)
    return query.first()


def _local_time(db: Session, company_id: int, value: Optional[datetime]) -> str:
    """``h:mm AM`` in the company's time zone (the refusal texts quote it)."""
    from app.services.company_time import company_zone
    from app.services.labor_ai_explain import fmt_time

    return fmt_time(value, company_zone(db, company_id))


def labor_ai_approved_detail(db: Session, company_id: int, entry: TimeEntry) -> str:
    return LABOR_AI_APPROVED_CLOCK_OUT_DETAIL.format(time=_local_time(db, company_id, entry.approved))


def labor_ai_closed_detail(db: Session, company_id: int, entry: TimeEntry) -> str:
    return LABOR_AI_CLOSED_CLOCK_DETAIL.format(time=_local_time(db, company_id, entry.clock_out))


def _refuse_entry_state(
    db: Session,
    company_id: int,
    entry: Optional[TimeEntry],
    actor: LaborActor,
    version: int,
    *,
    require_open: bool = False,
) -> TimeEntry:
    if entry is None:
        raise HTTPException(status_code=404, detail=TIME_ENTRY_NOT_FOUND_DETAIL)
    if actor.kind == "person" and entry.user_id == actor.user_id:
        raise HTTPException(status_code=403, detail=OWN_ENTRY_CLOCK_OUT_DETAIL)
    if entry.approved is not None:
        if entry.approval_source == TimeEntryApprovalSource.LABOR_AI.value:
            raise HTTPException(status_code=409, detail=labor_ai_approved_detail(db, company_id, entry))
        raise HTTPException(status_code=409, detail=APPROVED_ENTRY_CLOCK_OUT_DETAIL)
    if require_open and entry.clock_out is not None:
        raise HTTPException(status_code=409, detail=ENTRY_ALREADY_CLOSED_DETAIL)
    if int(entry.version or 1) != int(version):
        raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL)
    return entry


def _locked(query, skip_locked: bool):
    return query.populate_existing().with_for_update(skip_locked=skip_locked).first()


def apply_clock_out(
    db: Session,
    company_id: int,
    actor: LaborActor,
    audit: AuditService,
    time_entry_id: int,
    *,
    clock_out: datetime,
    reason: str,
    version: int,
    clock_out_source: str,
    now: Optional[datetime] = None,
    require_open: bool = False,
    skip_locked: bool = False,
    ledger: Optional[LedgerHook] = None,
    extra_audit: Optional[Dict[str, Any]] = None,
) -> ClockOutOutcome:
    """THE clock-out writer for a person's set-clock-out and Labor AI's close (hours only). Commits.

    Refusals, in order, all before any write: 404 not found (tenant-scoped); 403 a person's own
    entry (people only -- Labor AI has no own entry); 409 approved (Labor AI's own approval names
    itself); 409 already closed when ``require_open``; 409 stale ``version``; 422 a clock-out at
    or before the clock-in, or in the future. Lock order is operation, then work order, then the
    entry (the clock-out handler's order), each ``SKIP LOCKED`` when ``skip_locked`` (Labor AI):
    a row someone else holds raises :class:`LaborAiLockBusy` and nothing is written. The entry's
    state is re-checked under the locks, then ``ledger(entry)`` runs, then the JobCost lock and
    the REQUIRED audit rows (the global audit-chain lock last). It writes ``clock_out``,
    ``duration_hours`` and ``clock_out_source`` only -- never pieces, scrap, notes, type or source.
    """
    now = _naive_utc(now) if now is not None else datetime.utcnow()
    entry = _refuse_entry_state(
        db, company_id, _load_entry(db, company_id, time_entry_id), actor, version, require_open=require_open
    )

    new_clock_out = _naive_utc(clock_out)
    if new_clock_out <= entry.clock_in:
        raise HTTPException(status_code=422, detail=CLOCK_OUT_BEFORE_CLOCK_IN_DETAIL)
    if new_clock_out > now + FUTURE_SKEW:
        raise HTTPException(status_code=422, detail=CLOCK_OUT_IN_FUTURE_DETAIL)

    operation_id = entry.operation_id
    work_order_id = entry.work_order_id
    # Lock order: OPERATION, then WORK ORDER, then the entry.
    operation: Optional[WorkOrderOperation] = None
    if operation_id is not None:
        operation = _locked(
            tenant_query(db, WorkOrderOperation, company_id).filter(WorkOrderOperation.id == operation_id),
            skip_locked,
        )
        if operation is None and skip_locked:
            raise LaborAiLockBusy(f"operation {operation_id}")
    work_order: Optional[WorkOrder] = None
    if work_order_id is not None:
        # A soft-deleted work order still owns the hours its entries rolled up; the
        # correction follows the record (labor history), so no is_deleted filter here.
        work_order = _locked(tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id == work_order_id), skip_locked)
        if work_order is None and skip_locked:
            raise LaborAiLockBusy(f"work order {work_order_id}")
    locked_entry = _load_entry(db, company_id, time_entry_id, lock=True, skip_locked=skip_locked)
    if locked_entry is None and skip_locked:
        raise LaborAiLockBusy(f"time entry {time_entry_id}")
    entry = _refuse_entry_state(db, company_id, locked_entry, actor, version, require_open=require_open)
    if actor.is_labor_ai and work_order is not None and bool(work_order.is_deleted):
        # Rule R2 re-checked under the lock: soft-deleting a work order bumps no TimeEntry
        # version, so a delete landing between the sweep's read and this close would otherwise
        # slip past the version check. A person may still correct labor on a deleted job (above);
        # Labor AI never acts on one.
        raise HTTPException(status_code=409, detail=LABOR_AI_DELETED_WORK_ORDER_DETAIL)

    previous_clock_out = entry.clock_out
    previous_duration = entry.duration_hours
    was_open = previous_clock_out is None
    new_duration = (new_clock_out - entry.clock_in).total_seconds() / 3600

    if not was_open and previous_clock_out == new_clock_out:
        # Same time as already stored: nothing to change, no audit row.
        db.rollback()
        reloaded = _load_entry(db, company_id, time_entry_id)
        assert reloaded is not None
        return ClockOutOutcome(
            entry=reloaded,
            changed=False,
            previous_clock_out=previous_clock_out,
            previous_duration_hours=previous_duration,
        )

    old_contribution = 0.0 if was_open else float(previous_duration or 0)
    delta = new_duration - old_contribution
    plan = _plan_hours(db, company_id, entry, operation, work_order, was_open=was_open, delta=delta)
    bucket = _bucket_for(entry) if operation is not None else None

    # The ledger hook: under the row locks, after the re-check, before any write, JobCost or audit.
    if ledger is not None:
        ledger(entry)

    # --- writes ----------------------------------------------------------------------
    entry.clock_out = new_clock_out
    entry.clock_out_source = clock_out_source
    entry.duration_hours = new_duration
    if plan.applied:
        if operation is not None and plan.operation_hours_after is not None:
            if bucket == "setup":
                operation.actual_setup_hours = plan.operation_hours_after
            else:
                operation.actual_run_hours = plan.operation_hours_after
        if work_order is not None and plan.work_order_hours_after is not None:
            work_order.actual_hours = plan.work_order_hours_after

    job_cost_recomputed = False
    actual_cost_recomputed = False
    job_cost_before: Optional[float] = None
    job_cost_after: Optional[float] = None
    actual_cost_before: Optional[float] = None
    actual_cost_after: Optional[float] = None
    job_cost_skipped_reason: Optional[str] = None
    job_cost_snapshot_before: Optional[dict] = None
    job_cost: Optional[JobCost] = None
    try:
        db.flush()
        if work_order is not None:
            # The job cost is resolved and LOCKED the way the job-cost module's own writer does
            # (job_costing_access_service.resolve_job_cost(for_write=True)): FOR UPDATE OF the
            # JobCost so a concurrent Recalculate cannot rebuild the same labor lines alongside
            # this one (CostEntry has no version, so the loser would leave duplicates), and
            # never on a soft-deleted work order, whose job cost that module refuses to write.
            # Taken after the operation / work order / entry locks and before the audit writes,
            # so the global audit-chain lock still comes last.
            job_cost = (
                job_cost_query(db, company_id)
                .filter(JobCost.work_order_id == work_order.id, WorkOrder.is_deleted.is_(False))
                .with_for_update(of=JobCost)
                .first()
            )
            if job_cost is None and work_order.is_deleted:
                job_cost_skipped_reason = "work_order_deleted"
            if job_cost is not None:
                job_cost_before = float(job_cost.actual_total_cost or 0)
                job_cost_snapshot_before = {
                    "job_cost": job_cost_snapshot(job_cost),
                    "entries": [job_cost_snapshot(e) for e in job_cost.entries],
                }
                recompute_from_time_entries(db, job_cost=job_cost, company_id=company_id, user_id=actor.user_id)
                job_cost_after = float(job_cost.actual_total_cost or 0)
                job_cost_recomputed = True
            if (
                plan.applied
                and work_order.status == WorkOrderStatus.COMPLETE
                and is_labor_cost_rollup_enabled(company_id, db=db)
            ):
                actual_cost_before = float(work_order.actual_cost or 0)
                compute_and_store_actual_cost(db, work_order, company_id)
                actual_cost_after = float(work_order.actual_cost or 0)
                actual_cost_recomputed = True

        old_values: Dict[str, Any] = {
            "clock_out": to_utc_iso(previous_clock_out),
            "duration_hours": previous_duration,
        }
        new_values: Dict[str, Any] = {
            "clock_out": to_utc_iso(new_clock_out),
            "duration_hours": round(new_duration, 6),
        }
        if plan.applied:
            if plan.operation_hours_after is not None and bucket is not None:
                old_values[f"operation_actual_{bucket}_hours"] = plan.operation_hours_before
                new_values[f"operation_actual_{bucket}_hours"] = plan.operation_hours_after
            if plan.work_order_hours_after is not None:
                old_values["work_order_actual_hours"] = plan.work_order_hours_before
                new_values["work_order_actual_hours"] = plan.work_order_hours_after
        if actual_cost_recomputed:
            old_values["work_order_actual_cost"] = actual_cost_before
            new_values["work_order_actual_cost"] = actual_cost_after
        if actor.is_labor_ai:
            description = (
                f"Labor AI closed the clock of time entry {entry.id} (user {entry.user_id}) at "
                f"{to_utc_iso(new_clock_out)}: {reason}"
            )
        else:
            verb = "Closed" if was_open else "Corrected"
            description = (
                f"{verb} the clock-out of time entry {entry.id} (user {entry.user_id}) at "
                f"{to_utc_iso(new_clock_out)}: {reason}"
            )
        extra_data: Dict[str, Any] = {
            "reason": reason,
            "closed_open_entry": was_open,
            "entry_user_id": entry.user_id,
            "work_order_id": entry.work_order_id,
            "operation_id": entry.operation_id,
            "hours_delta": round(delta, 6),
            "hours_rederived": plan.applied,
            "hours_skipped_reason": plan.skipped_reason,
            "job_cost_recomputed": job_cost_recomputed,
            "job_cost_actual_total_before": job_cost_before,
            "job_cost_actual_total_after": job_cost_after,
            "job_cost_skipped_reason": job_cost_skipped_reason,
            "clock_out_source": clock_out_source,
        }
        if extra_audit:
            extra_data.update(extra_audit)
        with required_audit(db, SET_CLOCK_OUT_AUDIT_DETAIL):
            audit.log_update(
                resource_type="time_entry",
                resource_id=entry.id,
                resource_identifier=str(entry.id),
                old_values=old_values,
                new_values=new_values,
                description=description,
                action="time_entry_set_clock_out",
                extra_data=extra_data,
                required=True,
            )
            if job_cost is not None and job_cost_recomputed:
                # The rebuilt labor lines are a job-cost mutation: the same required
                # RECALCULATE evidence (before/after job cost and every line) the job-cost
                # module's own recalculate writes, in this transaction.
                audit.log_required(
                    "RECALCULATE",
                    "job_cost",
                    resource_id=job_cost.id,
                    resource_identifier=str(job_cost.id),
                    old_values=job_cost_snapshot_before,
                    new_values={
                        "job_cost": job_cost_snapshot(job_cost),
                        "entries": [job_cost_snapshot(e) for e in job_cost.entries],
                    },
                    company_id=company_id,
                    extra_data={"trigger": "time_entry_set_clock_out", "time_entry_id": entry.id},
                )
        db.commit()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL) from exc

    db.refresh(entry)
    return ClockOutOutcome(
        entry=entry,
        changed=True,
        previous_clock_out=previous_clock_out,
        previous_duration_hours=previous_duration,
        hours=HoursRederivation(
            applied=plan.applied,
            skipped_reason=plan.skipped_reason,
            hours_delta=round(delta, 6),
            operation_bucket=bucket,  # type: ignore[arg-type]
            operation_hours_before=plan.operation_hours_before,
            operation_hours_after=plan.operation_hours_after if plan.applied else plan.operation_hours_before,
            work_order_hours_before=plan.work_order_hours_before,
            work_order_hours_after=(plan.work_order_hours_after if plan.applied else plan.work_order_hours_before),
            job_cost_recomputed=job_cost_recomputed,
            actual_cost_recomputed=actual_cost_recomputed,
        ),
    )


def set_clock_out(
    db: Session,
    company_id: int,
    actor: User,
    audit: AuditService,
    time_entry_id: int,
    payload: SetClockOutRequest,
    *,
    now: Optional[datetime] = None,
) -> SetClockOutResponse:
    """Set another person's clock-out on an unapproved entry (hours only). Commits.

    The person's door onto :func:`apply_clock_out` (``clock_out_source = "supervisor"``). The
    caller (the route) has already applied the role gate and refused API tokens and kiosk
    badges. Refusals, in order, all before any write: 404 not found (tenant-scoped); 403 own
    entry; 409 approved; 409 stale version; 422 a clock-out at or before the clock-in; 422 a
    clock-out in the future. Its ledger hook labels Labor AI's ledger (an automatic close this
    person overrode, a shadow close they acted on, and Labor AI's suggestion next to what they
    set); it never changes what is written.
    """
    now = _naive_utc(now) if now is not None else datetime.utcnow()
    new_clock_out = _naive_utc(payload.clock_out)
    via_accept = bool(getattr(payload, "accepted_labor_ai_suggestion", False))

    def ledger(entry: TimeEntry) -> None:
        from app.services import labor_ai_decisions_service as decisions

        decisions.on_person_clock_out(db, company_id, entry, new_clock_out, actor, via_accept=via_accept, now=now)

    outcome = apply_clock_out(
        db,
        company_id,
        LaborActor.person(actor),
        audit,
        time_entry_id,
        clock_out=payload.clock_out,
        reason=payload.reason,
        version=payload.version,
        clock_out_source=TimeEntryClockOutSource.SUPERVISOR.value,
        now=now,
        ledger=ledger,
    )
    return SetClockOutResponse(
        entry=entry_row(db, company_id, actor, outcome.entry, now=now),
        changed=outcome.changed,
        previous_clock_out=outcome.previous_clock_out,
        previous_duration_hours=outcome.previous_duration_hours,
        hours=outcome.hours,
    )


def is_reviewer_user(user: Optional[User]) -> bool:
    """A user whose labor Labor AI never approves (segregation of duties): a labor reviewer role,
    a platform admin or a superuser."""
    if user is None:
        return False
    return _is_privileged(user) or user.role in LABOR_REVIEW_ROLES


def _pre137_unapproved(db: Session, company_id: int, time_entry_id: int) -> bool:
    from app.models.audit_log import AuditLog

    return (
        db.query(AuditLog.id)
        .filter(
            AuditLog.company_id == company_id,
            AuditLog.resource_type == "time_entry",
            AuditLog.action.in_(UNAPPROVE_AUDIT_ACTIONS),
            AuditLog.resource_id == time_entry_id,
        )
        .first()
        is not None
    )


def apply_time_entry_approval(
    db: Session,
    company_id: int,
    actor: LaborActor,
    audit: AuditService,
    time_entry_id: int,
    *,
    approve: bool,
    expected_version: Optional[int],
    skip_locked: bool = False,
    ledger: Optional[LedgerHook] = None,
    extra_audit: Optional[Dict[str, Any]] = None,
    forbid_labor_ai_refusals: bool = False,
) -> TimeEntry:
    """THE approval writer: a person's approve / unapprove and Labor AI's approve. Commits.

    Tenant-scoped. Refusals: 404 not found; 403 a person's own entry (segregation of duties);
    409 a stale ``expected_version``; 409 approving an entry still clocked in. Idempotent: an
    approve of an approved entry, or an unapprove of an unapproved one, returns it unchanged
    with no audit row. ``forbid_labor_ai_refusals`` (Labor AI) additionally refuses 409 an entry
    a person unapproved, an entry Labor AI closed itself, a reviewer's own labor and an entry on
    a deleted work order -- the assessment's rules, re-checked here under the lock. Labor AI
    locks the entry ``FOR UPDATE SKIP LOCKED`` (a held row raises :class:`LaborAiLockBusy`) and
    its audit row is REQUIRED (503, nothing saved); a person's stays best-effort, as before.
    Unapprove is a person's verb only and records ``approval_source = "revoked"``, so Labor AI
    never approves that entry again.
    """
    if actor.is_labor_ai and not approve:
        raise ValueError("Labor AI never clears an approval")
    query = tenant_query(db, TimeEntry, company_id).filter(TimeEntry.id == time_entry_id)
    if skip_locked:
        time_entry = _locked(query, True)
        if time_entry is None:
            if tenant_query(db, TimeEntry, company_id).filter(TimeEntry.id == time_entry_id).first() is not None:
                raise LaborAiLockBusy(f"time entry {time_entry_id}")
    else:
        time_entry = query.first()
    if not time_entry:
        raise HTTPException(status_code=404, detail=TIME_ENTRY_NOT_FOUND_DETAIL)

    # Segregation of duties: you cannot approve your own labor (even if you hold an
    # approver role). Unapprove is gated the same way for symmetry.
    if actor.kind == "person" and time_entry.user_id == actor.user_id:
        raise HTTPException(status_code=403, detail=OWN_ENTRY_APPROVAL_DETAIL)

    # The approver's read: when the caller says which version it saw, an entry changed since
    # (a supervisor's clock-out correction, say) is refused 409 rather than approved on hours
    # the approver never saw. version_id_col only catches a write concurrent with the flush.
    if expected_version is not None and int(time_entry.version or 1) != int(expected_version):
        raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL)

    old_approved = time_entry.approved
    old_approved_by = time_entry.approved_by
    old_source = time_entry.approval_source

    if approve:
        if time_entry.approved is not None:
            # Idempotent: already approved -> return current state (no second audit row).
            return time_entry
        # labor_review/2 step 1: an entry that is still clocked in cannot be signed off --
        # its owner's later clock-out would rewrite approved labor. Unapprove stays open
        # for an open entry approved before this rule, so it can be cleaned up.
        if time_entry.clock_out is None:
            raise HTTPException(status_code=409, detail=OPEN_ENTRY_APPROVAL_DETAIL)
        if forbid_labor_ai_refusals:
            _refuse_for_labor_ai(db, company_id, time_entry)
        time_entry.approved = datetime.utcnow()
        time_entry.approved_by = actor.user_id
        time_entry.approval_source = (
            TimeEntryApprovalSource.LABOR_AI.value if actor.is_labor_ai else TimeEntryApprovalSource.PERSON.value
        )
        action = "time_entry_approve"
        description = (
            f"Labor AI approved time entry {time_entry.id} (user {time_entry.user_id})"
            if actor.is_labor_ai
            else f"Approved time entry {time_entry.id} (user {time_entry.user_id})"
        )
    else:
        if time_entry.approved is None:
            # Idempotent: already un-approved -> no-op.
            return time_entry
        time_entry.approved = None
        time_entry.approved_by = None
        time_entry.approval_source = TimeEntryApprovalSource.REVOKED.value
        action = "time_entry_unapprove"
        description = f"Unapproved time entry {time_entry.id} (user {time_entry.user_id})"

    if ledger is not None:
        ledger(time_entry)
    elif actor.kind == "person" and actor.user is not None:
        from app.services import labor_ai_decisions_service as decisions

        if approve:
            decisions.on_person_approved(db, company_id, time_entry, actor.user)
        else:
            decisions.on_approval_cleared(db, company_id, time_entry, actor.user)

    extra: Dict[str, Any] = {"work_order_id": time_entry.work_order_id, "operation_id": time_entry.operation_id}
    if extra_audit:
        extra.update(extra_audit)
    # Tamper-evident audit (hash chain), flushed inside this unit of work so it commits
    # atomically with the approval flip. log_update computes the field-level diff.
    audit_kwargs: Dict[str, Any] = dict(
        resource_type="time_entry",
        resource_id=time_entry.id,
        resource_identifier=str(time_entry.id),
        old_values={
            "approved": to_utc_iso(old_approved),
            "approved_by": old_approved_by,
            "approval_source": old_source,
        },
        new_values={
            "approved": to_utc_iso(time_entry.approved),
            "approved_by": time_entry.approved_by,
            "approval_source": time_entry.approval_source,
        },
        description=description,
        action=action,
        extra_data=extra,
    )
    try:
        if actor.is_labor_ai:
            db.flush()
            with required_audit(db, APPROVAL_AUDIT_DETAIL):
                audit.log_update(required=True, **audit_kwargs)
        else:
            audit.log_update(**audit_kwargs)
        db.commit()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL) from exc
    db.refresh(time_entry)
    return time_entry


def _refuse_for_labor_ai(db: Session, company_id: int, entry: TimeEntry) -> None:
    """The assessment's approval rules, re-checked from the fresh (locked) row (409 each)."""
    if entry.approval_source == TimeEntryApprovalSource.REVOKED.value or (
        entry.approval_source is None and _pre137_unapproved(db, company_id, entry.id)
    ):
        raise HTTPException(status_code=409, detail=APPROVAL_REVOKED_DETAIL)
    if entry.approval_source is not None:
        raise HTTPException(status_code=409, detail=APPROVAL_REVOKED_DETAIL)
    if entry.clock_out_source == TimeEntryClockOutSource.LABOR_AI.value:
        raise HTTPException(status_code=409, detail=LABOR_AI_OWN_CLOSE_APPROVAL_DETAIL)
    owner = db.query(User).filter(User.id == entry.user_id).first()
    if owner is None or is_reviewer_user(owner):
        raise HTTPException(status_code=409, detail=LABOR_AI_REVIEWER_APPROVAL_DETAIL)
    if entry.work_order_id is not None:
        deleted = (
            db.query(WorkOrder.is_deleted)
            .filter(WorkOrder.id == entry.work_order_id, WorkOrder.company_id == company_id)
            .scalar()
        )
        if deleted is None or bool(deleted):
            raise HTTPException(status_code=409, detail=LABOR_AI_DELETED_WORK_ORDER_DETAIL)
