"""Labor AI's supervisor notifications (spec 5.4). Async; called from the worker only.

Three cron-direct dispatches through ``notification_dispatch.dispatch_direct``, each to its
catalog audience (``catalog_audience_for``), each sent at most once per its dedupe key:

* :func:`dispatch_open_clock_digest` -- ``labor.clocks_open_after_shift``: one digest per
  shift occurrence that ended with clocks still open (the sweep's ``alert_candidates``),
  keyed ``LaborOpenClockDigest`` / the shift end's UTC minute, or per production day without
  shifts (``LaborOpenClockDigestDay`` / YYYYMMDD).
* :func:`dispatch_daily_summary` -- ``labor_ai.daily_summary``: the previous production day's
  automatic closes / approvals, reverts / corrections and shadow would-dos, plus how many
  entries need a person now. Skipped when every count is zero; ``LaborAiDailySummary`` /
  YYYYMMDD.
* :func:`dispatch_paused` -- ``labor_ai.paused``: the sweep's breaker paused automatic
  closes. Only while ``auto_close`` is on; ``LaborAiPaused`` / YYYYMMDD.

CONTENT RULE (docs/NOTIFICATIONS.md section 11.1): titles and bodies carry counts, company-local
times, shift names and work-center names only -- never a person's name, a part number, an
operation name or an explanation. The dispatcher reads nothing back, so what is written here is
exactly what an inbox row or an email says.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models.labor_ai import LaborAiDecision, LaborAiDecisionAction, LaborAiDecisionMode, LaborAiDecisionStatus
from app.models.notification import Notification, NotificationLog
from app.services import notification_links as links
from app.services.company_time import company_zone
from app.services.labor_ai_assessment_service import assess_entries, effective_verdict
from app.services.labor_ai_explain import fmt_time
from app.services.labor_ai_settings_service import get_settings
from app.services.labor_ai_sweep_service import OpenClockAlertItem, sweep_entries
from app.services.notification_dispatch import catalog_audience_for, dispatch_direct
from app.services.production_calendar import ProductionCalendar, production_day, production_day_window_utc
from app.services.production_calendar_service import load_production_calendar

logger = logging.getLogger(__name__)

DIGEST_EVENT = "labor.clocks_open_after_shift"
SUMMARY_EVENT = "labor_ai.daily_summary"
PAUSED_EVENT = "labor_ai.paused"

DIGEST_RELATED_TYPE = "LaborOpenClockDigest"
DIGEST_DAY_RELATED_TYPE = "LaborOpenClockDigestDay"
SUMMARY_RELATED_TYPE = "LaborAiDailySummary"
PAUSED_RELATED_TYPE = "LaborAiPaused"

# Work-center names listed in a digest body before "and N more".
MAX_DIGEST_WORK_CENTERS = 5


def day_related_id(day: date) -> int:
    """A production day as ``YYYYMMDD`` (the day-keyed dedupe id)."""
    return day.year * 10000 + day.month * 100 + day.day


def shift_related_id(shift_end_utc: datetime) -> int:
    """A shift occurrence's dedupe id: its naive-UTC end, in whole minutes since the epoch."""
    naive = shift_end_utc.astimezone(timezone.utc).replace(tzinfo=None) if shift_end_utc.tzinfo else shift_end_utc
    return int((naive - datetime(1970, 1, 1)).total_seconds() // 60)


def already_sent(db: Session, company_id: int, event_key: str, related_type: str, related_id: int) -> bool:
    """A notification with this key already exists for this company (in-app row or email log)."""
    for model, key_column in ((Notification, Notification.event_key), (NotificationLog, NotificationLog.event_type)):
        hit = (
            db.query(model.id)
            .filter(
                model.company_id == company_id,
                key_column == event_key,
                model.related_type == related_type,
                model.related_id == related_id,
            )
            .first()
        )
        if hit is not None:
            return True
    return False


def _plural(count: int, singular: str, plural: Optional[str] = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _day_label(day: date) -> str:
    return f"{day.strftime('%b')} {day.day}"


# --------------------------------------------------------------------------------------
# Open-clock digest
# --------------------------------------------------------------------------------------
@dataclass
class _DigestGroup:
    related_type: str
    related_id: int
    label: str
    items: List[OpenClockAlertItem]


def _group_candidates(candidates: Iterable[OpenClockAlertItem], calendar: ProductionCalendar) -> List[_DigestGroup]:
    groups: Dict[Tuple[str, int], _DigestGroup] = {}
    for item in candidates:
        if item.entry_shift_end is not None:
            key = (DIGEST_RELATED_TYPE, shift_related_id(item.entry_shift_end))
            label = item.shift_name or "the shift"
        else:
            day = production_day(item.clock_in, calendar, item.work_center_id)
            key = (DIGEST_DAY_RELATED_TYPE, day_related_id(day))
            label = _day_label(day)
        group = groups.get(key)
        if group is None:
            group = groups[key] = _DigestGroup(related_type=key[0], related_id=key[1], label=label, items=[])
        elif group.label == "the shift" and item.shift_name:
            group.label = item.shift_name
        group.items.append(item)
    return sorted(groups.values(), key=lambda g: (g.related_type, g.related_id))


def _work_center_list(items: Sequence[OpenClockAlertItem]) -> str:
    names = sorted({item.work_center_name for item in items if item.work_center_name})
    if not names:
        return "an unassigned work center"
    shown = names[:MAX_DIGEST_WORK_CENTERS]
    text = ", ".join(shown)
    if len(names) > len(shown):
        text += f" and {len(names) - len(shown)} more"
    return text


def digest_text(group_label: str, is_shift: bool, items: Sequence[OpenClockAlertItem], tz) -> Tuple[str, str]:
    """(title, body) for one digest group. Counts, times and work-center names only."""
    count = len(items)
    noun = "clock" if count == 1 else "clocks"
    if is_shift:
        title = f"{count} {noun} still open after {group_label} ended"
    else:
        title = f"{count} {noun} still open from {group_label}"
    first = min(item.clock_in for item in items)
    last = max(item.clock_in for item in items)
    if first == last:
        started = f"Started at {fmt_time(first, tz)}"
    else:
        started = f"Started between {fmt_time(first, tz)} and {fmt_time(last, tz)}"
    body = f"{started} at {_work_center_list(items)}. Labor AI will not close these itself."
    return title, body


async def dispatch_open_clock_digest(
    db: Session,
    company_id: int,
    candidates: Sequence[OpenClockAlertItem],
    *,
    calendar: Optional[ProductionCalendar] = None,
) -> int:
    """One digest per shift occurrence (or production day) not already announced. Returns digests sent."""
    if not candidates:
        return 0
    calendar = calendar or load_production_calendar(db, company_id)
    tz = company_zone(db, company_id)
    sent = 0
    for group in _group_candidates(candidates, calendar):
        if already_sent(db, company_id, DIGEST_EVENT, group.related_type, group.related_id):
            continue
        title, body = digest_text(group.label, group.related_type == DIGEST_RELATED_TYPE, group.items, tz)
        await dispatch_direct(
            db,
            event_key=DIGEST_EVENT,
            company_id=company_id,
            recipients=catalog_audience_for(db, DIGEST_EVENT, company_id),
            related_type=group.related_type,
            related_id=group.related_id,
            title=title,
            body=body,
            link=links.LABOR_REVIEW_OPEN,
            context={"count": len(group.items), "link_path": links.LABOR_REVIEW_OPEN},
        )
        sent += 1
    return sent


# --------------------------------------------------------------------------------------
# Daily summary
# --------------------------------------------------------------------------------------
SUMMARY_KEYS = (
    "auto_closed",
    "auto_approved",
    "reverted",
    "overridden",
    "shadow_would_close",
    "shadow_would_approve",
    "needs_review",
)


def summary_counts(db: Session, company_id: int, day: date, *, now: Optional[datetime] = None) -> Dict[str, int]:
    """The decisions made on production ``day`` and how many entries need a person now. Pure read."""
    now = now or datetime.utcnow()
    calendar = load_production_calendar(db, company_id)
    start, end = production_day_window_utc(day, calendar)
    counts: Counter = Counter()
    rows = (
        db.query(
            LaborAiDecision.action,
            LaborAiDecision.mode,
            LaborAiDecision.status,
            LaborAiDecision.created_at,
            LaborAiDecision.resolved_at,
        )
        .filter(
            LaborAiDecision.company_id == company_id,
            ((LaborAiDecision.created_at >= start) & (LaborAiDecision.created_at < end))
            | ((LaborAiDecision.resolved_at >= start) & (LaborAiDecision.resolved_at < end)),
        )
        .all()
    )
    for action, mode, status, created_at, resolved_at in rows:
        created = created_at is not None and start <= created_at < end
        resolved = resolved_at is not None and start <= resolved_at < end
        if mode == LaborAiDecisionMode.AUTOMATIC.value and created:
            if action == LaborAiDecisionAction.CLOSE.value:
                counts["auto_closed"] += 1
            elif action == LaborAiDecisionAction.APPROVE.value:
                counts["auto_approved"] += 1
        if mode == LaborAiDecisionMode.SHADOW.value and created:
            if action == LaborAiDecisionAction.CLOSE.value:
                counts["shadow_would_close"] += 1
            elif action == LaborAiDecisionAction.APPROVE.value:
                counts["shadow_would_approve"] += 1
        if resolved and status == LaborAiDecisionStatus.REVERTED.value:
            counts["reverted"] += 1
        if resolved and status == LaborAiDecisionStatus.OVERRIDDEN.value:
            counts["overridden"] += 1
    settings = get_settings(db, company_id)
    if settings.enabled:
        entries = sweep_entries(db, company_id, now)
        assessments = assess_entries(db, company_id, entries, now=now, settings=settings, calendar=calendar)
        counts["needs_review"] = sum(
            1 for entry in entries if effective_verdict(assessments.get(entry.id), settings) == "needs_review"
        )
    return {key: int(counts.get(key, 0)) for key in SUMMARY_KEYS}


def summary_text(day: date, counts: Dict[str, int]) -> Tuple[str, str]:
    """(title, body) for the daily summary. Counts only."""
    closed, approved, need = counts["auto_closed"], counts["auto_approved"], counts["needs_review"]
    title = f"Labor AI: closed {closed}, approved {approved}, {need} need you"
    lines = [
        f"On {_day_label(day)} Labor AI closed {_plural(closed, 'forgotten clock')} "
        f"and approved {_plural(approved, 'time entry', 'time entries')}."
    ]
    if counts["reverted"] or counts["overridden"]:
        lines.append(
            f"People unapproved {counts['reverted']} and corrected the clock-out on {counts['overridden']} "
            "of its automatic changes."
        )
    if counts["shadow_would_close"] or counts["shadow_would_approve"]:
        lines.append(
            f"In shadow mode it would have closed {counts['shadow_would_close']} "
            f"and approved {counts['shadow_would_approve']}."
        )
    lines.append(f"{_plural(need, 'entry needs', 'entries need')} a person now.")
    return title, "\n".join(lines)


async def dispatch_daily_summary(db: Session, company_id: int, day: date, *, now: Optional[datetime] = None) -> bool:
    """The summary of production ``day``, at most once per company day. False when skipped."""
    related_id = day_related_id(day)
    if already_sent(db, company_id, SUMMARY_EVENT, SUMMARY_RELATED_TYPE, related_id):
        return False
    counts = summary_counts(db, company_id, day, now=now)
    if not any(counts.values()):
        return False
    title, body = summary_text(day, counts)
    await dispatch_direct(
        db,
        event_key=SUMMARY_EVENT,
        company_id=company_id,
        recipients=catalog_audience_for(db, SUMMARY_EVENT, company_id),
        related_type=SUMMARY_RELATED_TYPE,
        related_id=related_id,
        title=title,
        body=body,
        link=links.LABOR_REVIEW_NEEDS_YOU,
        context={**counts, "link_path": links.LABOR_REVIEW_NEEDS_YOU},
    )
    return True


# --------------------------------------------------------------------------------------
# Paused automatic closes
# --------------------------------------------------------------------------------------
def paused_text(count: int) -> Tuple[str, str]:
    title = "Labor AI paused automatic closes"
    body = (
        f"{_plural(count, 'forgotten clock was', 'forgotten clocks were')} due to close at once, more than usual, "
        "so Labor AI did not close them. They wait for a person in Labor Review."
    )
    return title, body


async def dispatch_paused(db: Session, company_id: int, count: int, day: date) -> bool:
    """Announce the breaker's pause, at most once per production day, and only while auto-close is on."""
    if not get_settings(db, company_id).auto_close:
        return False
    related_id = day_related_id(day)
    if already_sent(db, company_id, PAUSED_EVENT, PAUSED_RELATED_TYPE, related_id):
        return False
    title, body = paused_text(count)
    await dispatch_direct(
        db,
        event_key=PAUSED_EVENT,
        company_id=company_id,
        recipients=catalog_audience_for(db, PAUSED_EVENT, company_id),
        related_type=PAUSED_RELATED_TYPE,
        related_id=related_id,
        title=title,
        body=body,
        link=links.LABOR_REVIEW_NEEDS_YOU,
        context={"count": count, "link_path": links.LABOR_REVIEW_NEEDS_YOU},
    )
    return True
