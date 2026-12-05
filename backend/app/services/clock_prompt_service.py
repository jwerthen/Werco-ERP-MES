"""Server-computed clock prompts for the floor (Labor AI spec 5.1). PURE READ: writes nothing.

Two entry points, both polled by operator screens:

* :func:`prompts_for_user` -- the ``clock_prompts`` list on ``GET /shop-floor/my-active-job``:
  reminders about the CALLER's own open labor clocks (and ``not_clocked_in`` on a desk
  screen when an operator with recent labor has no clock running during a shift).
* :func:`roster_prompt_kinds` -- the roster ``prompt_kind`` on the kiosk / crew queue: a
  closed vocabulary with no text, one per open roster entry.

Both read the entries through ``assess_entries(mode="prompt")`` -- the SAME rules the sweep
and Labor Review use, so a floor prompt can never say something the review page disagrees
with. Prompt mode costs three queries (neighbours, operations, standards) whatever the row
count; the company's calendar, settings snapshot and single-job work-center set come from a
process-local 60-second cache (:func:`company_context`), so a poll adds no settings or
calendar reads while the cache is warm.

The cache is per process and per company. A settings change made through ``PUT
/labor-ai/settings`` reaches the floor within :data:`CACHE_TTL_SECONDS` (the PUT lives in
another package and does not clear it); :func:`clear_clock_prompt_cache` exists for tests
and for any writer that wants the change to apply at once.

Suppression (spec 5.1):

* a still-working answer inside ``still_working_hold_minutes`` that is newer than any
  stopped answer hides every prompt except ``open_on_closed_work``;
* an "I already stopped" answer newer than any still-working answer does not hide the
  prompt: it stays, carrying ``operator_stopped_confirmed_at``, so the screen can say "Your
  supervisor or Labor AI will set the time" instead of asking again.

With ``enabled`` off only the plain calendar rule (``past_shift_end``) runs; with
``operator_prompts`` off nothing is returned.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, FrozenSet, Iterable, List, Literal, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core.credentials import API_TOKEN_CLOCK_PROMPT, is_api_token_credential
from app.core.time_utils import to_utc_iso
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import User, UserRole
from app.schemas.clock_prompt import ClockPrompt, ClockPromptAnswerResponse, ClockPromptSupersededBy
from app.services.audit_service import AuditService
from app.services.labor_ai_assessment_service import (
    PROMPT_STALE_MINUTES,
    assess_entries,
    effective_verdict,
    shift_window_end,
)
from app.services.labor_ai_settings_service import LaborAiSettingsSnapshot, get_settings
from app.services.labor_ai_types import Assessment
from app.services.labor_review_service import STALE_TIME_ENTRY_DETAIL, labor_ai_closed_detail
from app.services.labor_shift import entry_shift_end, single_job_work_center_ids
from app.services.production_calendar import ProductionCalendar, shifts_at
from app.services.production_calendar_service import load_production_calendar

logger = logging.getLogger(__name__)

Surface = Literal["desk", "kiosk", "crew"]

CACHE_TTL_SECONDS = 60.0
# not_clocked_in: the operator must have clocked labor this recently to be reminded.
NOT_CLOCKED_IN_RECENT_DAYS = 14

LABOR_TYPES = (TimeEntryType.SETUP, TimeEntryType.RUN, TimeEntryType.REWORK, TimeEntryType.INSPECTION)
LABOR_TYPE_VALUES = frozenset(t.value for t in LABOR_TYPES)

# Most urgent first; the list is sorted by this, then by clock-in.
KIND_ORDER = (
    "open_on_closed_work",
    "superseded_same_machine",
    "past_shift_end",
    "longer_than_usual",
    "not_clocked_in",
)
_KIND_RANK = {kind: i for i, kind in enumerate(KIND_ORDER)}
INFO_KINDS = frozenset({"longer_than_usual", "not_clocked_in"})
UNANSWERABLE_KINDS = frozenset({"open_on_closed_work", "not_clocked_in"})
ROSTER_KINDS = frozenset({"past_shift_end", "longer_than_usual", "superseded_same_machine"})


# --------------------------------------------------------------------------------------
# Per-company cache: (calendar, settings snapshot, single-job work-center set)
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class CompanyPromptContext:
    calendar: ProductionCalendar
    settings: LaborAiSettingsSnapshot
    single_job: FrozenSet[int]


_cache: Dict[int, tuple] = {}
_cache_lock = threading.Lock()


def clear_clock_prompt_cache(company_id: Optional[int] = None) -> None:
    """Drop the cached context for one company (or every company)."""
    with _cache_lock:
        if company_id is None:
            _cache.clear()
        else:
            _cache.pop(company_id, None)


def company_context(db: Session, company_id: int) -> CompanyPromptContext:
    """The company's calendar, settings and single-job set, cached for :data:`CACHE_TTL_SECONDS`."""
    stamp = time.monotonic()
    with _cache_lock:
        hit = _cache.get(company_id)
        if hit is not None and stamp - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
    settings = get_settings(db, company_id)
    context = CompanyPromptContext(
        calendar=load_production_calendar(db, company_id),
        settings=settings,
        single_job=frozenset(single_job_work_center_ids(db, company_id, settings)),
    )
    with _cache_lock:
        _cache[company_id] = (stamp, context)
    return context


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------
def _type_value(entry: TimeEntry) -> str:
    value = entry.entry_type
    return getattr(value, "value", value) or ""


def _open_labor(entries: Iterable[TimeEntry], company_id: int) -> List[TimeEntry]:
    return [
        e
        for e in entries
        if e.company_id == company_id
        and e.clock_out is None
        and e.operation_id is not None
        and _type_value(e) in LABOR_TYPE_VALUES
    ]


def entry_work_center_id(entry: TimeEntry) -> Optional[int]:
    """The entry's work center, else its operation's (the assessment's rule)."""
    if entry.work_center_id is not None:
        return entry.work_center_id
    op = entry.operation
    return op.work_center_id if op is not None else None


def is_single_job_entry(entry: TimeEntry, single_job: FrozenSet[int]) -> bool:
    wc_id = entry_work_center_id(entry)
    return wc_id is not None and wc_id in single_job


def _stopped_answer(entry: TimeEntry) -> bool:
    stopped = entry.operator_stopped_confirmed_at
    sw = entry.still_working_confirmed_at
    return stopped is not None and (sw is None or stopped > sw)


def _held_by_still_working(entry: TimeEntry, kind: str, now: datetime, hold_minutes: int) -> bool:
    """A still-working answer inside the hold, newer than any stopped answer, hides the prompt."""
    if kind == "open_on_closed_work":
        return False
    sw = entry.still_working_confirmed_at
    if sw is None or sw < now - timedelta(minutes=int(hold_minutes)):
        return False
    stopped = entry.operator_stopped_confirmed_at
    return stopped is None or sw > stopped


def _calendar_kind(entry: TimeEntry, ctx: CompanyPromptContext, now: datetime) -> tuple:
    """The plain calendar rule (Labor AI off): past_shift_end once the entry's shift has ended."""
    shift_end = entry_shift_end(
        entry.clock_in, shift_window_end(entry.clock_in, now), ctx.calendar, entry_work_center_id(entry)
    )
    if shift_end is None or now < shift_end:
        return None, shift_end, False
    return "past_shift_end", shift_end, now > shift_end + timedelta(minutes=PROMPT_STALE_MINUTES)


def _kinds(
    db: Session,
    company_id: int,
    entries: Sequence[TimeEntry],
    ctx: CompanyPromptContext,
    now: datetime,
) -> Dict[int, tuple]:
    """entry id -> (kind or None, assessment or None, shift_end, stale), before suppression."""
    result: Dict[int, tuple] = {}
    if not entries:
        return result
    if not ctx.settings.enabled:
        for entry in entries:
            kind, shift_end, stale = _calendar_kind(entry, ctx, now)
            result[entry.id] = (kind, None, shift_end, stale)
        return result
    assessments = assess_entries(
        db,
        company_id,
        entries,
        now=now,
        settings=ctx.settings,
        calendar=ctx.calendar,
        mode="prompt",
        single_job_wc_ids=ctx.single_job,
    )
    for entry in entries:
        assessment = assessments.get(entry.id)
        if assessment is None:
            result[entry.id] = (None, None, None, False)
            continue
        result[entry.id] = (assessment.prompt_kind, assessment, assessment.entry_shift_end, bool(assessment.stale))
    return result


def _minutes(delta: timedelta) -> int:
    return max(0, int(delta.total_seconds() // 60))


def _prompt(
    entry: TimeEntry,
    kind: str,
    assessment: Optional[Assessment],
    shift_end: Optional[datetime],
    stale: bool,
    ctx: CompanyPromptContext,
    now: datetime,
) -> ClockPrompt:
    op = entry.operation
    wo = entry.work_order
    wc = entry.work_center
    expected_minutes: Optional[int] = None
    superseded_by: Optional[ClockPromptSupersededBy] = None
    auto_close_at: Optional[datetime] = None
    if assessment is not None:
        if kind == "longer_than_usual" and assessment.expected_hours is not None:
            expected_minutes = int(round(float(assessment.expected_hours) * 60))
        successor = assessment.successor
        if successor is not None and successor.valid_handoff:
            superseded_by = ClockPromptSupersededBy(
                time_entry_id=successor.time_entry_id,
                operation_name=successor.operation_name,
                clock_in=successor.clock_in,
            )
        if ctx.settings.auto_close and effective_verdict(assessment, ctx.settings) == "auto_closable":
            auto_close_at = assessment.action_due_at
    return ClockPrompt(
        kind=kind,  # type: ignore[arg-type]
        severity="info" if kind in INFO_KINDS else "warning",
        time_entry_id=entry.id,
        operation_id=entry.operation_id,
        clock_in=entry.clock_in,
        work_order_number=wo.work_order_number if wo is not None else None,
        unit_number=wo.unit_number if wo is not None else None,
        operation_number=op.operation_number if op is not None else None,
        operation_name=op.name if op is not None else None,
        work_center_id=entry_work_center_id(entry),
        work_center_name=wc.name if wc is not None else None,
        elapsed_minutes=_minutes(now - entry.clock_in),
        shift_end=shift_end,
        expected_minutes=expected_minutes,
        superseded_by=superseded_by,
        stale=stale,
        still_working_confirmed_at=entry.still_working_confirmed_at,
        operator_stopped_confirmed_at=entry.operator_stopped_confirmed_at,
        auto_close_at=auto_close_at,
        can_answer=kind not in UNANSWERABLE_KINDS,
    )


def _shift_running(calendar: ProductionCalendar, now: datetime) -> bool:
    if not calendar.has_shifts:
        return False
    if shifts_at(now, calendar, None):
        return True
    return any(shifts_at(now, calendar, wc_id) for wc_id in calendar.shifts_by_wc)


def _recent_labor(db: Session, company_id: int, user_id: int, now: datetime) -> bool:
    since = now - timedelta(days=NOT_CLOCKED_IN_RECENT_DAYS)
    row = db.execute(
        select(TimeEntry.id)
        .where(
            TimeEntry.company_id == company_id,
            TimeEntry.user_id == user_id,
            TimeEntry.entry_type.in_(LABOR_TYPES),
            TimeEntry.clock_in >= since,
        )
        .limit(1)
    ).first()
    return row is not None


def _not_clocked_in(
    db: Session,
    company_id: int,
    user: User,
    open_entries: Sequence[TimeEntry],
    ctx: CompanyPromptContext,
    now: datetime,
) -> Optional[ClockPrompt]:
    role = getattr(user.role, "value", user.role)
    if role != UserRole.OPERATOR.value:
        return None
    # Any open entry -- a break included -- means the operator is on the clock somewhere.
    if any(e.clock_out is None and e.company_id == company_id for e in open_entries):
        return None
    if not _shift_running(ctx.calendar, now):
        return None
    if not _recent_labor(db, company_id, user.id, now):
        return None
    return ClockPrompt(kind="not_clocked_in", severity="info", stale=False, can_answer=False)


def surface_for(user: Any, requested: Optional[str] = None) -> Surface:
    """Which floor screen is asking: the explicit ``surface`` query value when given, else
    derived from the credential -- a crew-station badge token is ``crew``, a badge / employee-ID
    session (``amr`` carries ``badge``) is ``kiosk``, anything else is ``desk``.

    Only ``desk`` can receive ``not_clocked_in``; a wrong guess therefore costs at most one
    informational nudge, never a missing warning.
    """
    if requested in ("desk", "kiosk", "crew"):
        return requested  # type: ignore[return-value]
    if getattr(user, "_token_scope", None) == "kiosk":
        return "crew"
    methods = getattr(user, "_auth_methods", None) or ()
    if "badge" in methods:
        return "kiosk"
    return "desk"


# --------------------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------------------
def prompts_for_user(
    db: Session,
    company_id: int,
    user: User,
    open_entries: Sequence[TimeEntry],
    *,
    now: Optional[datetime] = None,
    surface: Surface = "desk",
) -> List[Dict[str, Any]]:
    """The caller's ``clock_prompts`` (JSON-ready dicts, most urgent first).

    ``open_entries`` are the caller's own open entries with ``operation``, ``work_order`` and
    ``work_center`` loaded (``get_my_active_job`` joinedloads them). A failure in the
    computation is logged and answers ``[]`` -- a reminder must never take the poll down --
    except a database error, which is re-raised (the transaction is no longer usable).
    """
    now = now or datetime.utcnow()
    try:
        return _prompts_for_user(db, company_id, user, open_entries, now=now, surface=surface)
    except SQLAlchemyError:
        raise
    except Exception:  # noqa: BLE001 -- a reminder must never break the floor's poll
        logger.exception("clock prompts failed for company %s", company_id)
        return []


def _prompts_for_user(
    db: Session,
    company_id: int,
    user: User,
    open_entries: Sequence[TimeEntry],
    *,
    now: datetime,
    surface: Surface,
) -> List[Dict[str, Any]]:
    ctx = company_context(db, company_id)
    if not ctx.settings.operator_prompts:
        return []
    mine = [e for e in _open_labor(open_entries, company_id) if e.user_id == user.id]
    prompts: List[ClockPrompt] = []
    hold = ctx.settings.still_working_hold_minutes
    kinds = _kinds(db, company_id, mine, ctx, now)
    for entry in mine:
        kind, assessment, shift_end, stale = kinds.get(entry.id, (None, None, None, False))
        if kind is None:
            continue
        if not _stopped_answer(entry) and _held_by_still_working(entry, kind, now, hold):
            continue
        prompts.append(_prompt(entry, kind, assessment, shift_end, stale, ctx, now))
    if not mine and surface == "desk" and ctx.settings.enabled:
        nudge = _not_clocked_in(db, company_id, user, open_entries, ctx, now)
        if nudge is not None:
            prompts.append(nudge)
    prompts.sort(key=lambda p: (_KIND_RANK.get(p.kind, 99), p.clock_in or datetime.min, p.time_entry_id or 0))
    return [p.model_dump(mode="json") for p in prompts]


def roster_prompt_kinds(
    db: Session,
    company_id: int,
    open_entries: Sequence[TimeEntry],
    *,
    now: Optional[datetime] = None,
) -> Dict[int, Optional[str]]:
    """entry id -> the roster ``prompt_kind`` (``past_shift_end`` / ``longer_than_usual`` /
    ``superseded_same_machine``) or None, for every open labor entry given.

    Empty without a query when ``open_entries`` holds no open labor entry. Failures are
    handled as in :func:`prompts_for_user` (``{}``; a database error re-raises).
    """
    now = now or datetime.utcnow()
    labor = _open_labor(open_entries, company_id)
    if not labor:
        return {}
    try:
        return _roster_prompt_kinds(db, company_id, labor, now=now)
    except SQLAlchemyError:
        raise
    except Exception:  # noqa: BLE001 -- a reminder must never break the floor's poll
        logger.exception("roster clock prompts failed for company %s", company_id)
        return {}


def _roster_prompt_kinds(
    db: Session, company_id: int, labor: Sequence[TimeEntry], *, now: datetime
) -> Dict[int, Optional[str]]:
    ctx = company_context(db, company_id)
    if not ctx.settings.operator_prompts:
        return {}
    kinds = _kinds(db, company_id, labor, ctx, now)
    hold = ctx.settings.still_working_hold_minutes
    result: Dict[int, Optional[str]] = {}
    for entry in labor:
        kind = kinds.get(entry.id, (None,))[0]
        if kind == "open_on_closed_work":
            # Cannot occur on a queued/held operation; past its shift is the honest roster word.
            kind = "past_shift_end"
        if kind not in ROSTER_KINDS:
            result[entry.id] = None
            continue
        if _stopped_answer(entry) or _held_by_still_working(entry, kind, now, hold):
            # The operator has answered: the roster stops flagging them.
            result[entry.id] = None
            continue
        result[entry.id] = kind
    return result


# --------------------------------------------------------------------------------------
# The answer (spec 5.2): the operator's own "still working" / "I already stopped"
# --------------------------------------------------------------------------------------
# The same answer again within this window is a no-op: no write, no audit row, no version bump.
ANSWER_REPEAT_MINUTES = 5
TIME_ENTRY_NOT_FOUND_DETAIL = "Time entry not found"
CLOCK_ALREADY_CLOSED_DETAIL = "This clock is already closed."
ONLY_JOB_CLOCK_DETAIL = "Only a job clock can be answered."
ANSWER_AUDIT_ACTION = "time_entry_clock_prompt_answer"
# A "stopped" answer is the sole authority for a Labor AI operator_stopped close, so its audit
# row is REQUIRED (the route answers this 503 and saves nothing when it cannot be written).
STOPPED_ANSWER_AUDIT_DETAIL = "Your answer could not be recorded; nothing was changed. Try again."

_ANSWER_FIELDS = {
    "still_working": ("still_working_confirmed_at", "operator_stopped_confirmed_at"),
    "stopped": ("operator_stopped_confirmed_at", "still_working_confirmed_at"),
}


def _answer_response(
    entry: TimeEntry, answer: str, answered_at: datetime, hold_minutes: int
) -> ClockPromptAnswerResponse:
    resume = answered_at + timedelta(minutes=int(hold_minutes)) if answer == "still_working" else None
    return ClockPromptAnswerResponse(
        time_entry_id=entry.id, answer=answer, answered_at=answered_at, prompts_resume_at=resume  # type: ignore[arg-type]
    )


def answer_clock_prompt(
    db: Session,
    company_id: int,
    user: User,
    audit: AuditService,
    time_entry_id: int,
    answer: str,
    *,
    now: Optional[datetime] = None,
) -> ClockPromptAnswerResponse:
    """Record the caller's answer on their OWN open job clock. Never sets a clock-out time.

    Refusals, before any write: an API token 403 ``API_TOKEN_CLOCK_PROMPT``; not the caller's
    entry in the active company 404; a closed clock 409 (Labor AI's own text when Labor AI
    closed it); a break / downtime clock 409. A concurrent write (``StaleDataError``) is
    retried once on a fresh read, then 409 ``STALE_TIME_ENTRY_DETAIL``. The write bumps the
    entry's ``version``, so a sweep that assessed the clock before the answer cannot close it
    on that stale read. The ``time_entry_clock_prompt_answer`` audit row is REQUIRED for a
    ``stopped`` answer (it alone lets Labor AI close the clock as ``operator_stopped``, so it must
    be on the tamper-evident record: ``AuditWriteError`` propagates and the route rolls back with
    503 ``STOPPED_ANSWER_AUDIT_DETAIL``) and best-effort for ``still_working``.
    """
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_CLOCK_PROMPT)
    if answer not in _ANSWER_FIELDS:
        raise HTTPException(status_code=422, detail="Unknown answer")
    field_name, other_name = _ANSWER_FIELDS[answer]
    hold_minutes = get_settings(db, company_id).still_working_hold_minutes

    for attempt in (0, 1):
        query = db.query(TimeEntry).filter(
            TimeEntry.id == time_entry_id,
            TimeEntry.user_id == user.id,
            TimeEntry.company_id == company_id,
        )
        if attempt:
            query = query.populate_existing()
        entry = query.first()
        if entry is None:
            raise HTTPException(status_code=404, detail=TIME_ENTRY_NOT_FOUND_DETAIL)
        if entry.clock_out is not None:
            if entry.clock_out_source == "labor_ai":
                raise HTTPException(status_code=409, detail=labor_ai_closed_detail(db, company_id, entry))
            raise HTTPException(status_code=409, detail=CLOCK_ALREADY_CLOSED_DETAIL)
        if _type_value(entry) not in LABOR_TYPE_VALUES or entry.operation_id is None:
            raise HTTPException(status_code=409, detail=ONLY_JOB_CLOCK_DETAIL)

        stamp = now or datetime.utcnow()
        current = getattr(entry, field_name)
        other = getattr(entry, other_name)
        if (
            current is not None
            and stamp - current <= timedelta(minutes=ANSWER_REPEAT_MINUTES)
            and (other is None or current > other)
        ):
            # The same answer, just given and still the latest: nothing to write.
            return _answer_response(entry, answer, current, hold_minutes)

        old_values = {field_name: to_utc_iso(current)}
        setattr(entry, field_name, stamp)
        try:
            db.flush()
        except StaleDataError as exc:
            db.rollback()
            if attempt == 0:
                continue
            raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL) from exc
        audit.log_update(
            resource_type="time_entry",
            resource_id=entry.id,
            resource_identifier=str(entry.id),
            old_values=old_values,
            new_values={field_name: to_utc_iso(stamp)},
            description=(
                "Operator answered a clock prompt: still working"
                if answer == "still_working"
                else "Operator answered a clock prompt: already stopped"
            ),
            action=ANSWER_AUDIT_ACTION,
            extra_data={"answer": answer, "work_order_id": entry.work_order_id, "operation_id": entry.operation_id},
            required=answer == "stopped",
        )
        try:
            db.commit()
        except StaleDataError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL) from exc
        return _answer_response(entry, answer, stamp, hold_minutes)
    raise HTTPException(status_code=409, detail=STALE_TIME_ENTRY_DETAIL)  # pragma: no cover
