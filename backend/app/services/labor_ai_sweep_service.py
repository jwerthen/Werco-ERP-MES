"""Labor AI's sweep: close forgotten clocks, approve plausible labor, fill blank estimates.

``run_sweep`` is the autopilot (spec section 3.10). It holds the company's lease, re-reads the
master switch, assesses the sweep's entry set once (a pure read), then acts on each due entry in
its OWN transaction through exactly the two writers people use --
``labor_review_service.apply_clock_out`` and ``apply_time_entry_approval`` -- as the
``LaborActor.labor_ai()`` system actor. Before each automatic action the settings row is
re-read (``FOR SHARE`` on Postgres), so switching automation off stops the next action. When a
switch is off, an otherwise-due action is recorded once as a ``shadow`` decision instead.

Safety rails: a writer that cannot take a row lock (a person holds it) skips the entry
(``skipped_busy``); the ``(company, entry, action, mode)`` unique index makes every automatic
action happen at most once; a circuit breaker records every SOFT close as shadow when an
unusual number come due in one sweep; approvals are capped per sweep. The sweep returns alert
candidates and dispatches nothing (the cron job owns notifications).

``preview`` and ``summary`` are pure reads for the Admin screen and Labor Review.
"""

from __future__ import annotations

import logging
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.core.time_utils import to_utc_iso
from app.db.session import reset_session_after_failure
from app.db.tenant_filter import tenant_query
from app.models.labor_ai import LaborAiDecision, LaborAiDecisionStatus, LaborTimeStandard
from app.models.time_entry import TimeEntry
from app.services import labor_ai_decisions_service as decisions
from app.services.labor_ai_assessment_service import (
    ALERT_AFTER_SHIFT_END_MINUTES,
    LABOR_TYPES,
    assess_entries,
    effective_verdict,
)
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_ai_explain import auto_close_reason
from app.services.labor_ai_settings_service import LaborAiSettingsSnapshot, get_settings, read_settings_for_action
from app.services.labor_ai_state_service import (
    acquire_lease,
    get_state,
    record_sweep,
    release_lease,
    renew_lease,
    sweep_is_stale,
)
from app.services.labor_ai_types import HARD_ANCHORS, Assessment
from app.services.labor_review_service import LaborActor, LaborAiLockBusy, apply_clock_out, apply_time_entry_approval
from app.services.labor_shift import NO_SHIFT_IDLE_HOURS, entry_shift_name
from app.services.production_calendar import ProductionCalendar, production_day
from app.services.production_calendar_service import load_production_calendar

logger = logging.getLogger(__name__)

SWEEP_WINDOW_DAYS = 14
MAX_AUTO_APPROVALS_PER_SWEEP = 200
BREAKER_MIN_THRESHOLD = 25
BREAKER_MULTIPLIER = 3
BREAKER_HISTORY_DAYS = 14
FILL_RECENT_DAYS = 2
ACCURACY_MIN_ROWS = 20
ACCURACY_WINDOW_DAYS = 30


class _NoLongerEligible(Exception):
    """The fresh, locked row no longer qualifies (a newer still-working answer)."""


@dataclass
class OpenClockAlertItem:
    """One open clock a supervisor should see (the cron groups and dispatches; the sweep never does)."""

    time_entry_id: int
    user_id: int
    operation_id: Optional[int]
    work_order_id: Optional[int]
    work_center_id: Optional[int]
    work_center_name: Optional[str]
    clock_in: datetime
    entry_shift_end: Optional[datetime]
    shift_name: Optional[str]
    reasons: Tuple[str, ...] = ()


@dataclass
class SweepResult:
    closed: int = 0
    approved: int = 0
    shadow_closes: int = 0
    shadow_approvals: int = 0
    estimates_filled: int = 0
    skipped_races: int = 0
    skipped_busy: int = 0
    paused: bool = False
    paused_count: int = 0
    alert_candidates: List[OpenClockAlertItem] = field(default_factory=list)
    errors: int = 0
    busy: bool = False
    disabled: bool = False
    learned: bool = False
    shadows_compared: int = 0
    # The pass outlived its lease and another holder took it: it stopped acting.
    lease_lost: bool = False

    def as_summary(self) -> Dict[str, Any]:
        """JSON-friendly counts (``labor_ai_state.last_sweep_summary``); no person, no entry list."""
        summary = asdict(self)
        summary.pop("alert_candidates", None)
        summary["alert_candidates"] = len(self.alert_candidates)
        return summary


@dataclass(frozen=True)
class _Action:
    entry_id: int
    version: int
    assessment: Assessment


# --------------------------------------------------------------------------------------
# The entry set
# --------------------------------------------------------------------------------------
def sweep_entries(db: Session, company_id: int, now: datetime) -> List[TimeEntry]:
    """Open labor entries (any age) plus closed, never-approved ones from the last 14 days."""
    cutoff = now - timedelta(days=SWEEP_WINDOW_DAYS)
    return (
        tenant_query(db, TimeEntry, company_id)
        .options(
            joinedload(TimeEntry.operation),
            joinedload(TimeEntry.work_order),
            joinedload(TimeEntry.work_center),
        )
        .filter(
            TimeEntry.entry_type.in_(LABOR_TYPES),
            or_(
                TimeEntry.clock_out.is_(None),
                and_(
                    TimeEntry.approved.is_(None),
                    TimeEntry.approval_source.is_(None),
                    TimeEntry.clock_out >= cutoff,
                ),
            ),
        )
        .order_by(TimeEntry.clock_in, TimeEntry.id)
        .all()
    )


def _has_standards(db: Session, company_id: int) -> bool:
    return (
        db.query(LaborTimeStandard.id).filter(LaborTimeStandard.company_id == company_id).limit(1).first() is not None
    )


def breaker_threshold(db: Session, company_id: int, *, now: datetime, calendar: ProductionCalendar) -> int:
    """``max(25, 3 x median daily SOFT automatic closes over the trailing 14 production days)``."""
    since = now - timedelta(days=BREAKER_HISTORY_DAYS + 1)
    rows = (
        db.query(LaborAiDecision.created_at, LaborAiDecision.anchor)
        .filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.action == decisions.CLOSE,
            LaborAiDecision.mode == decisions.AUTOMATIC,
            LaborAiDecision.created_at >= since,
        )
        .all()
    )
    today = production_day(now, calendar)
    days = [today - timedelta(days=offset) for offset in range(1, BREAKER_HISTORY_DAYS + 1)]
    per_day: Counter[date] = Counter()
    for created_at, anchor in rows:
        if anchor in HARD_ANCHORS:
            continue
        per_day[production_day(created_at, calendar)] += 1
    median = statistics.median([per_day.get(day, 0) for day in days])
    return int(max(BREAKER_MIN_THRESHOLD, BREAKER_MULTIPLIER * median))


def _paused_entry_ids(db: Session, company_id: int, settings: LaborAiSettingsSnapshot) -> set:
    """Entries whose close was recorded as SHADOW while ``auto_close`` was on (the breaker paused
    them): they wait for a person and are never closed automatically later."""
    enabled_at = settings.auto_close_enabled_at
    if not settings.auto_close or enabled_at is None:
        return set()
    return {
        entry_id
        for (entry_id,) in db.query(LaborAiDecision.time_entry_id).filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.action == decisions.CLOSE,
            LaborAiDecision.mode == decisions.SHADOW,
            LaborAiDecision.created_at >= enabled_at,
        )
    }


def _is_due(assessment: Assessment, now: datetime) -> bool:
    return assessment.action_due_at is not None and assessment.action_due_at <= now


# --------------------------------------------------------------------------------------
# One action
# --------------------------------------------------------------------------------------
def _run_one(
    db: Session, company_id: int, result: SweepResult, unit: str, fn: Callable[[], Optional[str]]
) -> Optional[str]:
    """Run one action in its own transaction; on failure reset the session and count it."""
    try:
        return fn()
    except LaborAiLockBusy:
        reset_session_after_failure(db, unit)
        result.skipped_busy += 1
    except _NoLongerEligible:
        reset_session_after_failure(db, unit)
        result.skipped_races += 1
    except IntegrityError:
        reset_session_after_failure(db, unit)
        result.skipped_races += 1
    except HTTPException as exc:
        reset_session_after_failure(db, unit)
        if exc.status_code < 500:
            result.skipped_races += 1
        else:
            result.errors += 1
            logger.warning("Labor AI %s failed: %s", unit, exc.detail)
    except SQLAlchemyError:
        reset_session_after_failure(db, unit)
        result.errors += 1
        logger.warning("Labor AI %s failed", unit, exc_info=True)
    return None


def _close(
    db: Session,
    company_id: int,
    action: _Action,
    *,
    now: datetime,
    trigger: str,
    triggered_by: Optional[int],
    settings: LaborAiSettingsSnapshot,
) -> str:
    assessment = action.assessment
    assert assessment.suggested_clock_out is not None
    audit = LaborAiAudit(db, company_id, trigger=trigger, triggered_by=triggered_by)
    hold = timedelta(minutes=int(settings.still_working_hold_minutes))
    extra_audit: Dict[str, Any] = {"anchor": assessment.anchor, "confidence": round(float(assessment.confidence), 4)}

    def ledger(entry: TimeEntry) -> None:
        # Re-check under the lock: a still-working answer newer than the assessment wins.
        working = entry.still_working_confirmed_at
        stopped = entry.operator_stopped_confirmed_at
        if stopped is not None:
            # The operator's "stopped" answer (read under the lock) travels with the close's audit
            # row, so the authority for an operator_stopped close is on the tamper-evident record.
            extra_audit["operator_stopped_confirmed_at"] = to_utc_iso(stopped)
        if (
            assessment.anchor != "operator_stopped"
            and working is not None
            and working >= now - hold
            and (stopped is None or working > stopped)
        ):
            raise _NoLongerEligible(f"time entry {entry.id}")
        # Contradictory evidence always waits for a person, whatever anchors the close (the
        # operator's "stopped" answer included): never close before a moment the operator
        # confirmed they were still working, read here under the lock so a race cannot slip one in.
        if "conflicting_activity" in assessment.reasons or (
            working is not None and assessment.suggested_clock_out < working
        ):
            raise _NoLongerEligible(f"time entry {entry.id}")
        decision = decisions.record_automatic(
            db,
            company_id,
            entry,
            assessment,
            action=decisions.CLOSE,
            trigger=trigger,
            triggered_by=triggered_by,
            now=now,
        )
        audit.with_decision(decision.id)

    apply_clock_out(
        db,
        company_id,
        LaborActor.labor_ai(),
        audit,
        action.entry_id,
        clock_out=assessment.suggested_clock_out,
        reason=auto_close_reason(assessment.explanation),
        version=action.version,
        clock_out_source="labor_ai",
        now=now,
        require_open=True,
        skip_locked=True,
        ledger=ledger,
        extra_audit=extra_audit,
    )
    return "ok"


def _approve(
    db: Session,
    company_id: int,
    action: _Action,
    *,
    now: datetime,
    trigger: str,
    triggered_by: Optional[int],
) -> str:
    assessment = action.assessment
    audit = LaborAiAudit(db, company_id, trigger=trigger, triggered_by=triggered_by)

    def ledger(entry: TimeEntry) -> None:
        decision = decisions.record_automatic(
            db,
            company_id,
            entry,
            assessment,
            action=decisions.APPROVE,
            trigger=trigger,
            triggered_by=triggered_by,
            now=now,
        )
        audit.with_decision(decision.id)

    apply_time_entry_approval(
        db,
        company_id,
        LaborActor.labor_ai(),
        audit,
        action.entry_id,
        approve=True,
        expected_version=action.version,
        skip_locked=True,
        ledger=ledger,
        extra_audit={"reasons": list(assessment.reasons), "confidence": round(float(assessment.confidence), 4)},
        forbid_labor_ai_refusals=True,
    )
    return "ok"


def _shadow(
    db: Session,
    company_id: int,
    action: _Action,
    kind: str,
    *,
    now: datetime,
    trigger: str,
    triggered_by: Optional[int],
) -> bool:
    entry = tenant_query(db, TimeEntry, company_id).filter(TimeEntry.id == action.entry_id).first()
    if entry is None:
        return False
    row = decisions.record_shadow(
        db, company_id, entry, action.assessment, action=kind, trigger=trigger, triggered_by=triggered_by, now=now
    )
    return row is not None


# --------------------------------------------------------------------------------------
# The sweep
# --------------------------------------------------------------------------------------
# A long sweep renews its lease after the lazy first learn and every this-many actions.
LEASE_RENEW_EVERY_ACTIONS = 25


def _keep_lease(db: Session, company_id: int, token: str, result: SweepResult) -> bool:
    """Renew the lease between actions; False (and ``result.lease_lost``) when it was lost."""
    try:
        if renew_lease(db, company_id, token):
            return True
    except SQLAlchemyError:
        reset_session_after_failure(db, "labor_ai lease renewal")
    result.lease_lost = True
    return False


def run_sweep(
    db: Session,
    company_id: int,
    *,
    now: Optional[datetime] = None,
    trigger: str = "sweep",
    triggered_by: Optional[int] = None,
    lease_token: Optional[str] = None,
) -> SweepResult:
    """One Labor AI pass for one company (commits per action). Returns alert candidates; dispatches nothing.

    Pass ``lease_token`` when the caller already holds the company's lease (Run now); otherwise
    the ``sweep`` lease is taken here, and a held lease returns ``SweepResult(busy=True)``.
    """
    now = now or datetime.utcnow()
    token = lease_token
    if token is None:
        token = acquire_lease(db, company_id, "sweep", now=now)
        if token is None:
            return SweepResult(busy=True)
    try:
        return _sweep(db, company_id, now=now, trigger=trigger, triggered_by=triggered_by, lease_token=token)
    finally:
        if lease_token is None:
            try:
                release_lease(db, company_id, token)
            except SQLAlchemyError:
                reset_session_after_failure(db, "labor_ai lease release")
                release_lease(db, company_id, token)


def _sweep(
    db: Session,
    company_id: int,
    *,
    now: datetime,
    trigger: str,
    triggered_by: Optional[int],
    lease_token: str,
) -> SweepResult:
    result = SweepResult()
    settings = get_settings(db, company_id)
    if not settings.enabled:
        result.disabled = True
        return result

    state = get_state(db, company_id)
    last_sweep_at = state.last_sweep_at if state is not None else None
    if (state is None or state.last_learned_at is None) and not _has_standards(db, company_id):
        from app.services.labor_standards_service import learn_company

        learn_company(db, company_id, now=now, trigger=trigger, triggered_by=triggered_by, lease_token=lease_token)
        result.learned = True
        if not _keep_lease(db, company_id, lease_token, result):
            return result

    calendar = load_production_calendar(db, company_id)
    entries = sweep_entries(db, company_id, now)
    assessments = assess_entries(db, company_id, entries, now=now, settings=settings, calendar=calendar)

    closes: List[_Action] = []
    approvals: List[_Action] = []
    open_ids: List[int] = []
    for entry in entries:
        assessment = assessments.get(entry.id)
        if assessment is None:
            continue
        spec = _Action(entry_id=entry.id, version=int(entry.version or 1), assessment=assessment)
        if entry.clock_out is None:
            open_ids.append(entry.id)
            if assessment.verdict == "auto_closable" and _is_due(assessment, now):
                closes.append(spec)
        elif assessment.verdict == "auto_approvable" and _is_due(assessment, now):
            approvals.append(spec)
    # The alert pass reads these plain values after every commit below has expired the rows.
    alert_inputs = {
        entry.id: (
            entry.user_id,
            entry.operation_id,
            entry.work_order_id,
            entry.work_center_id,
            entry.work_center.name if entry.work_center is not None else None,
            entry.clock_in,
        )
        for entry in entries
        if entry.clock_out is None
    }
    db.commit()  # end the read transaction; each action below runs in its own

    # 1. closes, breaker first --------------------------------------------------------------
    closed_ids: set = set()
    if closes:
        paused_before = _paused_entry_ids(db, company_id, settings)
        closes = [c for c in closes if c.entry_id not in paused_before]
        if settings.auto_close:
            soft_new = [
                c
                for c in closes
                if c.assessment.anchor not in HARD_ANCHORS
                and (last_sweep_at is None or (c.assessment.action_due_at or now) > last_sweep_at)
            ]
            if len(soft_new) > breaker_threshold(db, company_id, now=now, calendar=calendar):
                paused_ids = {c.entry_id for c in soft_new}
                result.paused = True
                result.paused_count = len(paused_ids)
                for spec in [c for c in closes if c.entry_id in paused_ids]:
                    _run_one(
                        db,
                        company_id,
                        result,
                        f"labor_ai shadow close {spec.entry_id}",
                        lambda spec=spec: _count_shadow(
                            result,
                            "close",
                            _shadow(
                                db,
                                company_id,
                                spec,
                                decisions.CLOSE,
                                now=now,
                                trigger=trigger,
                                triggered_by=triggered_by,
                            ),
                        ),
                    )
                closes = [c for c in closes if c.entry_id not in paused_ids]
        db.commit()
        for index, spec in enumerate(closes):
            if (
                index
                and index % LEASE_RENEW_EVERY_ACTIONS == 0
                and not _keep_lease(db, company_id, lease_token, result)
            ):
                return result
            if not _close_one(db, company_id, spec, result, now=now, trigger=trigger, triggered_by=triggered_by):
                if result.disabled:
                    break
                continue
            closed_ids.add(spec.entry_id)
        if result.disabled:
            return _finish(db, company_id, result, now)

    # 2. approvals ---------------------------------------------------------------------------
    approvals.sort(key=lambda a: (a.assessment.action_due_at or now, a.entry_id))
    automatic_attempts = 0
    for index, spec in enumerate(approvals):
        if (
            (index or closes)
            and index % LEASE_RENEW_EVERY_ACTIONS == 0
            and not _keep_lease(db, company_id, lease_token, result)
        ):
            return result
        try:
            # Held (FOR SHARE on Postgres) through the action: an Admin switching automation off
            # waits for this one action and stops the next.
            fresh = read_settings_for_action(db, company_id)
        except SQLAlchemyError:
            reset_session_after_failure(db, f"labor_ai settings re-read {spec.entry_id}")
            result.errors += 1
            continue
        if fresh is not None and not fresh.enabled:
            db.rollback()
            result.disabled = True
            break
        if fresh is not None and fresh.auto_approve:
            if automatic_attempts >= MAX_AUTO_APPROVALS_PER_SWEEP:
                db.rollback()
                continue
            automatic_attempts += 1
            done = _run_one(
                db,
                company_id,
                result,
                f"labor_ai approve {spec.entry_id}",
                lambda spec=spec: (_approve(db, company_id, spec, now=now, trigger=trigger, triggered_by=triggered_by)),
            )
            if done:
                result.approved += 1
            continue
        db.rollback()
        _run_one(
            db,
            company_id,
            result,
            f"labor_ai shadow approve {spec.entry_id}",
            lambda spec=spec: _count_shadow(
                result,
                "approve",
                _shadow(db, company_id, spec, decisions.APPROVE, now=now, trigger=trigger, triggered_by=triggered_by),
            ),
        )
    if result.disabled:
        return _finish(db, company_id, result, now)

    # 3. estimates -------------------------------------------------------------------------
    if settings.fill_estimates:
        from app.services.labor_estimate_fill_service import fill_recent

        try:
            fill = fill_recent(db, company_id, since=now - timedelta(days=FILL_RECENT_DAYS), now=now, trigger=trigger)
            result.estimates_filled = int(fill.filled)
        except SQLAlchemyError:
            reset_session_after_failure(db, "labor_ai estimate fill")
            result.errors += 1
            logger.warning("Labor AI estimate fill failed for company %s", company_id, exc_info=True)

    # 4. alert candidates (returned, never dispatched) ---------------------------------------
    alert_after = timedelta(minutes=ALERT_AFTER_SHIFT_END_MINUTES)
    for entry_id in open_ids:
        if entry_id in closed_ids:
            continue
        assessment = assessments.get(entry_id)
        if assessment is None or effective_verdict(assessment, settings) != "needs_review":
            continue
        user_id, operation_id, work_order_id, wc_id, wc_name, clock_in = alert_inputs[entry_id]
        shift_end = assessment.entry_shift_end
        if shift_end is not None:
            due = shift_end + alert_after
        else:
            base = assessment.lower_bound or clock_in
            due = base + timedelta(hours=NO_SHIFT_IDLE_HOURS) + alert_after
        if now < due:
            continue
        result.alert_candidates.append(
            OpenClockAlertItem(
                time_entry_id=entry_id,
                user_id=user_id,
                operation_id=operation_id,
                work_order_id=work_order_id,
                work_center_id=wc_id,
                work_center_name=wc_name,
                clock_in=clock_in,
                entry_shift_end=shift_end,
                shift_name=(entry_shift_name(clock_in, None, calendar, wc_id) if shift_end is not None else None),
                reasons=tuple(assessment.reasons),
            )
        )

    return _finish(db, company_id, result, now)


def _count_shadow(result: SweepResult, kind: str, recorded: bool) -> Optional[str]:
    if recorded:
        if kind == "close":
            result.shadow_closes += 1
        else:
            result.shadow_approvals += 1
        return "ok"
    return None


def _close_one(
    db: Session,
    company_id: int,
    spec: _Action,
    result: SweepResult,
    *,
    now: datetime,
    trigger: str,
    triggered_by: Optional[int],
) -> bool:
    """Re-read the switch, then close (automatic) or record shadow. True when the clock was closed."""
    try:
        fresh = read_settings_for_action(db, company_id)
    except SQLAlchemyError:
        reset_session_after_failure(db, f"labor_ai settings re-read {spec.entry_id}")
        result.errors += 1
        return False
    if fresh is not None and not fresh.enabled:
        db.rollback()
        result.disabled = True
        return False
    automatic = bool(
        fresh is not None
        and fresh.auto_close
        and fresh.auto_close_enabled_at is not None
        and spec.assessment.action_due_at is not None
        and spec.assessment.action_due_at >= fresh.auto_close_enabled_at
    )
    if fresh is not None and fresh.auto_close and not automatic:
        # Switched on after this became due (the backlog guard): a person decides it.
        db.rollback()
        return False
    if not automatic:
        db.rollback()
        _run_one(
            db,
            company_id,
            result,
            f"labor_ai shadow close {spec.entry_id}",
            lambda: _count_shadow(
                result,
                "close",
                _shadow(db, company_id, spec, decisions.CLOSE, now=now, trigger=trigger, triggered_by=triggered_by),
            ),
        )
        return False
    assert fresh is not None
    done = _run_one(
        db,
        company_id,
        result,
        f"labor_ai close {spec.entry_id}",
        lambda: _close(db, company_id, spec, now=now, trigger=trigger, triggered_by=triggered_by, settings=fresh),
    )
    if done:
        result.closed += 1
        return True
    return False


def _finish(db: Session, company_id: int, result: SweepResult, now: datetime) -> SweepResult:
    try:
        result.shadows_compared = decisions.resolve_operator_closed_shadows(db, company_id, now=now)
        record_sweep(db, company_id, now=now, summary=result.as_summary())
        db.commit()
    except SQLAlchemyError:
        reset_session_after_failure(db, "labor_ai sweep bookkeeping")
        result.errors += 1
        logger.warning("Labor AI sweep bookkeeping failed for company %s", company_id, exc_info=True)
    return result


# --------------------------------------------------------------------------------------
# Pure reads: preview and summary
# --------------------------------------------------------------------------------------
def _assess_sweep_set(
    db: Session, company_id: int, now: datetime, settings: LaborAiSettingsSnapshot
) -> Tuple[List[TimeEntry], Dict[int, Assessment]]:
    calendar = load_production_calendar(db, company_id)
    entries = sweep_entries(db, company_id, now)
    return entries, assess_entries(db, company_id, entries, now=now, settings=settings, calendar=calendar)


def _close_accuracy(db: Session, company_id: int, now: datetime) -> Tuple[Optional[Dict[str, Any]], Optional[float]]:
    """|final - proposed| over edited rows and independent shadow comparisons (``via_accept`` not true)."""
    since = now - timedelta(days=ACCURACY_WINDOW_DAYS)
    rows = (
        db.query(
            LaborAiDecision.mode,
            LaborAiDecision.status,
            LaborAiDecision.proposed_clock_out,
            LaborAiDecision.final_clock_out,
            LaborAiDecision.via_accept,
            LaborAiDecision.resolved_by,
        )
        .filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.action.in_((decisions.CLOSE, decisions.CORRECT)),
            LaborAiDecision.created_at >= since,
            LaborAiDecision.proposed_clock_out.isnot(None),
            LaborAiDecision.final_clock_out.isnot(None),
        )
        .all()
    )
    diffs: List[float] = []
    accepted = 0
    person_rows = 0
    for mode, status, proposed, final, via_accept, resolved_by in rows:
        comparable = (
            (mode == decisions.REVIEWED)
            or (mode == decisions.SHADOW and status == LaborAiDecisionStatus.COMPARED.value)
            or (mode == decisions.AUTOMATIC and status == LaborAiDecisionStatus.OVERRIDDEN.value)
        )
        if not comparable:
            continue
        if resolved_by is not None:
            person_rows += 1
            if via_accept:
                accepted += 1
        if via_accept:
            continue
        diffs.append(abs((final - proposed).total_seconds()) / 60.0)
    accuracy = None
    if len(diffs) >= ACCURACY_MIN_ROWS:
        ordered = sorted(diffs)
        p90_index = min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))
        accuracy = {
            "n_edited_or_independent": len(diffs),
            "median_abs_minutes": round(statistics.median(ordered), 1),
            "p90_abs_minutes": round(ordered[p90_index], 1),
        }
    rate = round(accepted / person_rows, 3) if person_rows else None
    return accuracy, rate


def preview(db: Session, company_id: int, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What Labor AI would do right now (``GET /labor-ai/preview``). PURE: writes nothing."""
    now = now or datetime.utcnow()
    settings = get_settings(db, company_id)
    entries, assessments = _assess_sweep_set(db, company_id, now, settings)
    would_close = would_close_hard = would_approve = backlog = needs_review = 0
    for entry in entries:
        assessment = assessments.get(entry.id)
        if assessment is None:
            continue
        if effective_verdict(assessment, settings) == "needs_review":
            needs_review += 1
        due = _is_due(assessment, now)
        if entry.clock_out is None and due:
            closable = assessment.verdict == "auto_closable" or "automation_backlog" in assessment.reasons
            if closable:
                would_close += 1
                if assessment.anchor in HARD_ANCHORS:
                    would_close_hard += 1
                if not settings.auto_close or "automation_backlog" in assessment.reasons:
                    backlog += 1
        elif entry.clock_out is not None and due and assessment.verdict == "auto_approvable":
            would_approve += 1
    shadow_counts = dict(
        db.query(LaborAiDecision.action, func.count(LaborAiDecision.id))
        .filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.mode == decisions.SHADOW,
            LaborAiDecision.created_at >= now - timedelta(days=7),
        )
        .group_by(LaborAiDecision.action)
        .all()
    )
    accuracy, rate = _close_accuracy(db, company_id, now)
    return {
        "would_close_now": would_close,
        "would_close_hard": would_close_hard,
        "would_approve_now": min(would_approve, MAX_AUTO_APPROVALS_PER_SWEEP),
        "backlog_open_due": backlog,
        "needs_review": needs_review,
        "shadow_last_7_days": {
            "close": int(shadow_counts.get(decisions.CLOSE, 0)),
            "approve": int(shadow_counts.get(decisions.APPROVE, 0)),
        },
        "close_accuracy": accuracy,
        "acceptance_rate": rate,
    }


def state_out(db: Session, company_id: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    state = get_state(db, company_id)
    return {
        "last_learned_at": state.last_learned_at if state is not None else None,
        "last_learn_summary": state.last_learn_summary if state is not None else None,
        "last_sweep_at": state.last_sweep_at if state is not None else None,
        "last_sweep_summary": state.last_sweep_summary if state is not None else None,
        "sweep_stale": sweep_is_stale(state, now),
    }


def summary(db: Session, company_id: int, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Labor AI at a glance (``GET /labor-ai/summary``). PURE: writes nothing."""
    now = now or datetime.utcnow()
    settings = get_settings(db, company_id)
    needs_open = needs_closed = ready = 0
    if settings.enabled:
        entries, assessments = _assess_sweep_set(db, company_id, now, settings)
        for entry in entries:
            verdict = effective_verdict(assessments.get(entry.id), settings)
            if verdict == "needs_review":
                if entry.clock_out is None:
                    needs_open += 1
                else:
                    needs_closed += 1
            elif verdict == "auto_approvable" and entry.clock_out is not None:
                ready += 1
    since = now - timedelta(days=7)
    rows = (
        db.query(
            LaborAiDecision.action,
            LaborAiDecision.mode,
            LaborAiDecision.status,
            LaborAiDecision.via_accept,
            LaborAiDecision.resolved_by,
            LaborAiDecision.created_at,
            LaborAiDecision.resolved_at,
        )
        .filter(
            LaborAiDecision.company_id == company_id,
            or_(LaborAiDecision.created_at >= since, LaborAiDecision.resolved_at >= since),
        )
        .all()
    )
    last7 = Counter()
    for action, mode, status, via_accept, resolved_by, created_at, resolved_at in rows:
        created_recent = created_at is not None and created_at >= since
        resolved_recent = resolved_at is not None and resolved_at >= since
        if mode == decisions.AUTOMATIC and created_recent:
            last7["auto_closed" if action == decisions.CLOSE else "auto_approved"] += 1
        if mode == decisions.SHADOW and created_recent:
            last7["shadow_would_close" if action == decisions.CLOSE else "shadow_would_approve"] += 1
        if resolved_recent and status == LaborAiDecisionStatus.REVERTED.value:
            last7["reverted"] += 1
        if resolved_recent and status == LaborAiDecisionStatus.OVERRIDDEN.value:
            last7["overridden"] += 1
        if mode == decisions.REVIEWED and resolved_recent and resolved_by is not None:
            last7["accepted" if via_accept else "edited"] += 1
    std = (
        db.query(
            func.count(LaborTimeStandard.id),
            func.sum(case((LaborTimeStandard.key_kind == "laser_program", 1), else_=0)),
            func.sum(case((LaborTimeStandard.key_kind.in_(("part_op_wc", "part_op")), 1), else_=0)),
            func.max(LaborTimeStandard.last_sample_at),
        )
        .filter(LaborTimeStandard.company_id == company_id)
        .one()
    )
    return {
        "enabled": settings.enabled,
        "auto_approve": settings.auto_approve,
        "auto_close": settings.auto_close,
        "state": state_out(db, company_id, now),
        "needs_review_open": needs_open,
        "needs_review_closed": needs_closed,
        "ready_to_approve": ready,
        "last_7_days": {
            key: int(last7.get(key, 0))
            for key in (
                "auto_closed",
                "auto_approved",
                "reverted",
                "overridden",
                "shadow_would_close",
                "shadow_would_approve",
                "accepted",
                "edited",
            )
        },
        "standards": {
            "total": int(std[0] or 0),
            "laser_programs": int(std[1] or 0),
            "part_operations": int(std[2] or 0),
            "newest_sample_at": std[3],
        },
    }


__all__: Sequence[str] = (
    "OpenClockAlertItem",
    "SweepResult",
    "run_sweep",
    "sweep_entries",
    "breaker_threshold",
    "preview",
    "summary",
    "state_out",
    "MAX_AUTO_APPROVALS_PER_SWEEP",
)
