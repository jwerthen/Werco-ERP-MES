"""Labor AI's activity ledger: ``labor_ai_decisions`` (the never-twice guard and accuracy labels).

Three kinds of row (``mode``):

* ``automatic`` -- Labor AI acted. Written by :func:`record_automatic` from inside the writer's
  ledger hook, i.e. under the row locks, after the re-check and before JobCost and the audit
  (lock order settings -> op -> WO -> entry -> decision -> JobCost -> audit). The full unique
  ``(company_id, time_entry_id, action, mode)`` makes a second attempt raise ``IntegrityError``
  -> the caller rolls back and skips: Labor AI acts on an entry at most once per action.
* ``shadow`` -- Labor AI would have acted (its switch is off, or the breaker paused it).
  :func:`record_shadow` INSERTs one row and commits, taking no other row lock.
* ``reviewed`` -- Labor AI's suggestion next to what a person set, written inside the person's
  own correction (:func:`on_person_clock_out`).

Every person-side hook is BEST-EFFORT inside a savepoint: a ledger label must never refuse or
roll back a person's correction. Every query carries ``company_id``; nothing here writes
``audit_logs`` (the ledger is Labor AI's bookkeeping; the audit rows are the writers').
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.labor_ai import (
    LEARNER_VERSION,
    LaborAiDecision,
    LaborAiDecisionAction,
    LaborAiDecisionMode,
    LaborAiDecisionStatus,
)
from app.models.time_entry import TimeEntry
from app.models.user import User
from app.services.labor_ai_types import Assessment

logger = logging.getLogger(__name__)

EXPLANATION_MAX = 500
CLOSE = LaborAiDecisionAction.CLOSE.value
APPROVE = LaborAiDecisionAction.APPROVE.value
CORRECT = LaborAiDecisionAction.CORRECT.value
AUTOMATIC = LaborAiDecisionMode.AUTOMATIC.value
SHADOW = LaborAiDecisionMode.SHADOW.value
REVIEWED = LaborAiDecisionMode.REVIEWED.value


def _evidence(assessment: Assessment) -> Optional[Dict[str, Any]]:
    """The assessment's evidence (ids and numbers only -- never a person's name)."""
    evidence = dict(assessment.evidence or {})
    if assessment.successor is not None:
        evidence.setdefault("successor_entry_id", assessment.successor.time_entry_id)
    return evidence or None


def _row(
    company_id: int,
    entry: TimeEntry,
    assessment: Assessment,
    *,
    action: str,
    mode: str,
    status: str,
    trigger: str,
    triggered_by: Optional[int],
    now: datetime,
) -> LaborAiDecision:
    return LaborAiDecision(
        company_id=company_id,
        time_entry_id=entry.id,
        action=action,
        mode=mode,
        status=status,
        entry_version=int(entry.version or 1),
        proposed_clock_out=assessment.suggested_clock_out if action != APPROVE else None,
        lower_bound=assessment.lower_bound,
        upper_bound=assessment.upper_bound,
        anchor=assessment.anchor,
        confidence=float(assessment.confidence or 0.0),
        reasons=list(assessment.reasons),
        explanation=(assessment.explanation or "")[:EXPLANATION_MAX],
        evidence=_evidence(assessment),
        trigger=trigger,
        triggered_by=triggered_by,
        learner_version=LEARNER_VERSION,
        created_at=now,
        updated_at=now,
    )


def record_automatic(
    db: Session,
    company_id: int,
    entry: TimeEntry,
    assessment: Assessment,
    *,
    action: str,
    trigger: str,
    triggered_by: Optional[int] = None,
    now: Optional[datetime] = None,
) -> LaborAiDecision:
    """INSERT the ``automatic``/``applied`` row and flush (inside the writer's ledger hook).

    A row for the same entry/action already exists -> ``IntegrityError`` propagates; the
    caller rolls the whole action back (never twice).
    """
    if action not in (CLOSE, APPROVE):
        raise ValueError(f"Labor AI acts automatically only to close or approve, not {action!r}")
    if entry.company_id != company_id:
        raise ValueError("time entry belongs to another company")
    row = _row(
        company_id,
        entry,
        assessment,
        action=action,
        mode=AUTOMATIC,
        status=LaborAiDecisionStatus.APPLIED.value,
        trigger=trigger,
        triggered_by=triggered_by,
        now=now or datetime.utcnow(),
    )
    db.add(row)
    db.flush()
    return row


def record_shadow(
    db: Session,
    company_id: int,
    entry: TimeEntry,
    assessment: Assessment,
    *,
    action: str,
    trigger: str,
    triggered_by: Optional[int] = None,
    now: Optional[datetime] = None,
) -> Optional[LaborAiDecision]:
    """Record once that Labor AI would have acted. Commits its own one-row transaction.

    Returns None when the row already exists (recorded by an earlier sweep).
    """
    if entry.company_id != company_id:
        raise ValueError("time entry belongs to another company")
    exists = (
        db.query(LaborAiDecision.id)
        .filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.time_entry_id == entry.id,
            LaborAiDecision.action == action,
            LaborAiDecision.mode == SHADOW,
        )
        .first()
    )
    if exists is not None:
        return None
    row = _row(
        company_id,
        entry,
        assessment,
        action=action,
        mode=SHADOW,
        status=LaborAiDecisionStatus.RECORDED.value,
        trigger=trigger,
        triggered_by=triggered_by,
        now=now or datetime.utcnow(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return row


def _decisions(db: Session, company_id: int, entry_id: int, *, action: str):
    return db.query(LaborAiDecision).filter(
        LaborAiDecision.company_id == company_id,
        LaborAiDecision.time_entry_id == entry_id,
        LaborAiDecision.action == action,
    )


def on_person_clock_out(
    db: Session,
    company_id: int,
    entry: TimeEntry,
    final_clock_out: datetime,
    actor: User,
    *,
    via_accept: bool = False,
    now: Optional[datetime] = None,
) -> None:
    """A person set ``entry``'s clock-out: label the ledger (BEST-EFFORT, in a savepoint).

    Runs inside the person's writer, under the row locks, on the PRE-write row. An automatic
    close becomes ``overridden``; a shadow close becomes ``compared``; each records the final
    time, who and when, and ``via_accept``. Then Labor AI's own suggestion for the entry (one
    pure single-entry assessment) is upserted as the ``reviewed`` row next to the person's time.
    """
    now = now or datetime.utcnow()
    try:
        with db.begin_nested():
            for row in _decisions(db, company_id, entry.id, action=CLOSE).filter(
                LaborAiDecision.mode.in_((AUTOMATIC, SHADOW))
            ):
                if row.mode == AUTOMATIC and row.status == LaborAiDecisionStatus.APPLIED.value:
                    row.status = LaborAiDecisionStatus.OVERRIDDEN.value
                elif row.mode == SHADOW and row.status == LaborAiDecisionStatus.RECORDED.value:
                    row.status = LaborAiDecisionStatus.COMPARED.value
                else:
                    continue
                row.final_clock_out = final_clock_out
                row.resolved_by = actor.id
                row.resolved_at = now
                row.via_accept = via_accept
                row.updated_at = now
            _upsert_reviewed(db, company_id, entry, final_clock_out, actor, via_accept=via_accept, now=now)
            db.flush()
    except SQLAlchemyError:
        logger.warning("Labor AI ledger label skipped for time entry %s", entry.id, exc_info=True)
    except Exception:  # noqa: BLE001 - a label must never refuse a person's correction
        logger.warning("Labor AI reviewed-row computation failed for time entry %s", entry.id, exc_info=True)


def _upsert_reviewed(
    db: Session,
    company_id: int,
    entry: TimeEntry,
    final_clock_out: datetime,
    actor: User,
    *,
    via_accept: bool,
    now: datetime,
) -> None:
    from app.services.labor_ai_assessment_service import assess_entries
    from app.services.labor_ai_settings_service import get_settings
    from app.services.production_calendar_service import load_production_calendar

    settings = get_settings(db, company_id)
    if not settings.enabled:
        return
    calendar = load_production_calendar(db, company_id)
    assessment = assess_entries(db, company_id, [entry], now=now, settings=settings, calendar=calendar).get(entry.id)
    if assessment is None or assessment.suggested_clock_out is None:
        return
    action = CORRECT if entry.clock_out is not None else CLOSE
    existing = (
        db.query(LaborAiDecision)
        .filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.time_entry_id == entry.id,
            LaborAiDecision.mode == REVIEWED,
        )
        .order_by(LaborAiDecision.id)
        .first()
    )
    if existing is None:
        existing = _row(
            company_id,
            entry,
            assessment,
            action=action,
            mode=REVIEWED,
            status=LaborAiDecisionStatus.RECORDED.value,
            trigger="person",
            triggered_by=actor.id,
            now=now,
        )
        db.add(existing)
    else:
        # Corrected again: the row keeps one suggestion-vs-final pair, the latest one.
        existing.entry_version = int(entry.version or 1)
        existing.proposed_clock_out = assessment.suggested_clock_out
        existing.lower_bound = assessment.lower_bound
        existing.upper_bound = assessment.upper_bound
        existing.anchor = assessment.anchor
        existing.confidence = float(assessment.confidence or 0.0)
        existing.reasons = list(assessment.reasons)
        existing.explanation = (assessment.explanation or "")[:EXPLANATION_MAX]
        existing.evidence = _evidence(assessment)
        existing.updated_at = now
    existing.final_clock_out = final_clock_out
    existing.via_accept = via_accept
    existing.resolved_by = actor.id
    existing.resolved_at = now


def on_person_approved(
    db: Session, company_id: int, entry: TimeEntry, actor: User, *, now: Optional[datetime] = None
) -> None:
    """A person approved: a recorded shadow approve becomes ``compared`` (BEST-EFFORT)."""
    _resolve(db, company_id, entry, actor, action=APPROVE, mode=SHADOW, to=LaborAiDecisionStatus.COMPARED, now=now)


def on_approval_cleared(
    db: Session, company_id: int, entry: TimeEntry, actor: User, *, now: Optional[datetime] = None
) -> None:
    """A person unapproved: an automatic approve becomes ``reverted``, a shadow one ``moot`` (BEST-EFFORT)."""
    _resolve(db, company_id, entry, actor, action=APPROVE, mode=AUTOMATIC, to=LaborAiDecisionStatus.REVERTED, now=now)
    _resolve(db, company_id, entry, actor, action=APPROVE, mode=SHADOW, to=LaborAiDecisionStatus.MOOT, now=now)


def _resolve(
    db: Session,
    company_id: int,
    entry: TimeEntry,
    actor: Optional[User],
    *,
    action: str,
    mode: str,
    to: LaborAiDecisionStatus,
    now: Optional[datetime],
) -> None:
    now = now or datetime.utcnow()
    open_status = LaborAiDecisionStatus.APPLIED.value if mode == AUTOMATIC else LaborAiDecisionStatus.RECORDED.value
    try:
        with db.begin_nested():
            for row in _decisions(db, company_id, entry.id, action=action).filter(
                LaborAiDecision.mode == mode, LaborAiDecision.status == open_status
            ):
                row.status = to.value
                row.resolved_by = actor.id if actor is not None else None
                row.resolved_at = now
                row.updated_at = now
            db.flush()
    except SQLAlchemyError:
        logger.warning("Labor AI ledger label skipped for time entry %s", entry.id, exc_info=True)


def resolve_operator_closed_shadows(db: Session, company_id: int, *, now: Optional[datetime] = None) -> int:
    """Shadow closes whose entry the operator (or a completion/hold) closed since: ``compared``.

    The entry's own close is the comparison label (``final_clock_out``); ``resolved_by`` stays
    NULL (no reviewer acted). Flushes; the sweep commits. Returns the number resolved.
    """
    now = now or datetime.utcnow()
    rows = (
        db.query(LaborAiDecision, TimeEntry.clock_out)
        .join(
            TimeEntry,
            (TimeEntry.id == LaborAiDecision.time_entry_id) & (TimeEntry.company_id == company_id),
        )
        .filter(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.action == CLOSE,
            LaborAiDecision.mode == SHADOW,
            LaborAiDecision.status == LaborAiDecisionStatus.RECORDED.value,
            TimeEntry.clock_out.isnot(None),
        )
        .all()
    )
    for row, clock_out in rows:
        row.status = LaborAiDecisionStatus.COMPARED.value
        row.final_clock_out = clock_out
        row.via_accept = False
        row.resolved_at = now
        row.updated_at = now
    if rows:
        db.flush()
    return len(rows)
