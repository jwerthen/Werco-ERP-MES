"""The kiosk's "my suggestions" read (PR 8): a person's own floor suggestions and the office's answers.

Behind ``GET /shop-floor/my-change-suggestions``. **This module is a PURE READ and must never grow a
write path** -- no ``AuditService``, no event, no reconcile, no commit (the ``part_change_floor_view``
mould). That keeps the route safe for a 60-second kiosk poll and for a narrowed token's GET rule.

Who "me" is
-----------
``PartChangeEntry.author_id == user.id`` and ``kind == floor_suggestion``, in the active company. On
the single-operator ``/kiosk`` that is the session user; on the crew station, the badge holder whose
5-minute token made the call. There is deliberately no ``user_id`` parameter. Every source counts
(``kiosk``, ``app``); workbook rows (``import``) follow the narrower rule below. A suggestion on a
soft-deleted part is left out, matching who the ``change_log.response_posted`` notification reaches.

Which rows (the window)
-----------------------
* ``open`` / ``under_review`` / ``approved``: always, whatever their age.
* ``rejected`` / ``implemented``: while the last activity is within :data:`MY_SUGGESTIONS_CLOSED_DAYS`.
* A suggestion is never ``withdrawn`` or ``superseded`` -- those verbs accept engineering changes only --
  so there is no filter for them, and none should be added.

The activity clock, ``last_activity_at``, is the latest LIVE ``responded`` or ``status_changed`` event,
else the entry's ``created_at`` -- never ``updated_at``, which moves on office edits of the title or
links. "Live" means ``event.created_at > entry.created_at``: the workbook import stamps the sheet's
response event with the entry's own ``created_at``, and a real ``respond`` always lands strictly
later. So an imported row's sheet answer is never NEW (``responded_at`` stays ``None``; the day shows
as ``response_on``), and an imported closed row with no live event is hidden; an imported open row is
shown like any other.

``has_new_response`` is stateless: a live response within :data:`MY_SUGGESTIONS_NEW_HOURS`. No
``seen_at`` column -- a GET that wrote one would stop being a pure read.

What rides to the floor
-----------------------
Label, title, status, part / work order / unit context and the response snapshot. NEVER the
description, the photo or the author fields. The response text itself is withheld for a crew-station
badge token minted without a PIN (owner decision 2026-12-11, Q1): on that shared tablet a typed
employee ID is enough to mint one, so the office's free text needs the PIN. Withholding omits the
whole response snapshot -- the text, the responder's name, ``response_on`` and ``responded_at`` --
leaving only ``has_response`` / ``has_new_response`` / ``response_text_withheld``. The ``/kiosk``
session (badge-only included) and the office get all of it.

Query budget: ONE SELECT for the whole window (entries + the grouped event subquery + part, work
order and responder joins), whatever the row count.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session, aliased

from app.core.credentials import KIOSK_TOKEN_SCOPE
from app.core.floor_pin import AUTH_METHOD_PIN
from app.db.tenant_filter import tenant_query
from app.models.part import Part
from app.models.part_change import (
    EVENT_RESPONDED,
    EVENT_STATUS_CHANGED,
    KIND_FLOOR_SUGGESTION,
    SOURCE_IMPORT,
    STATUS_APPROVED,
    STATUS_IMPLEMENTED,
    STATUS_OPEN,
    STATUS_REJECTED,
    STATUS_UNDER_REVIEW,
    PartChangeEntry,
    PartChangeEvent,
    entry_label,
)
from app.models.user import User
from app.models.work_order import WorkOrder
from app.schemas.part_change import MySuggestionItem, MySuggestionsResponse

# Closed suggestions stay on the strip this long after their last activity.
MY_SUGGESTIONS_CLOSED_DAYS = 30
# A live response is "new" this long after it was written.
MY_SUGGESTIONS_NEW_HOURS = 72
MY_SUGGESTIONS_DEFAULT_LIMIT = 20
MY_SUGGESTIONS_MAX_LIMIT = 50

# The suggestion half of ``OPEN_STATUSES`` (approved included -- wider than the office tab's count).
OPEN_SUGGESTION_STATUSES = (STATUS_OPEN, STATUS_UNDER_REVIEW, STATUS_APPROVED)
CLOSED_SUGGESTION_STATUSES = (STATUS_REJECTED, STATUS_IMPLEMENTED)


def response_text_allowed(user: Any) -> bool:
    """False only for a crew-station badge token (``scope="kiosk"``) whose ``amr`` carries no PIN."""
    if getattr(user, "_token_scope", None) != KIOSK_TOKEN_SCOPE:
        return True
    return AUTH_METHOD_PIN in (getattr(user, "_auth_methods", None) or ())


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo is not None else value


@dataclass(frozen=True)
class _Row:
    item: MySuggestionItem
    sort_activity: datetime


def my_suggestions(
    db: Session,
    company_id: int,
    user: Any,
    *,
    limit: int = MY_SUGGESTIONS_DEFAULT_LIMIT,
    now: Optional[datetime] = None,
) -> MySuggestionsResponse:
    """The caller's own floor suggestions in the window, newest news first. Reads only."""
    now = _naive_utc(now) if now is not None else datetime.utcnow()
    closed_cutoff = now - timedelta(days=MY_SUGGESTIONS_CLOSED_DAYS)
    new_cutoff = now - timedelta(hours=MY_SUGGESTIONS_NEW_HOURS)
    user_id = user.id

    entry = PartChangeEntry
    event = PartChangeEvent
    # One grouped read of the live events of THIS person's suggestions (never per row).
    live_events = (
        db.query(
            event.entry_id.label("entry_id"),
            func.max(case((event.kind == EVENT_RESPONDED, event.created_at), else_=None)).label("responded_at"),
            func.max(event.created_at).label("last_event_at"),
        )
        .join(entry, entry.id == event.entry_id)
        .filter(
            event.company_id == company_id,
            entry.company_id == company_id,
            entry.author_id == user_id,
            entry.kind == KIND_FLOOR_SUGGESTION,
            event.kind.in_((EVENT_RESPONDED, EVENT_STATUS_CHANGED)),
            event.created_at > entry.created_at,
        )
        .group_by(event.entry_id)
        .subquery()
    )
    responder = aliased(User)
    last_activity = func.coalesce(live_events.c.last_event_at, entry.created_at)

    rows = (
        tenant_query(db, entry, company_id)
        .join(Part, and_(Part.id == entry.part_id, Part.company_id == company_id, Part.is_deleted.is_(False)))
        .outerjoin(live_events, live_events.c.entry_id == entry.id)
        # No is_deleted filter on the work order, on purpose: the number the suggestion was raised
        # against is a historical record (invariant 3), not a live selection.
        .outerjoin(WorkOrder, and_(WorkOrder.id == entry.work_order_id, WorkOrder.company_id == company_id))
        # No company_id term on the responder, on purpose: only the name of the user stored on a row of
        # THIS tenant is read, and a platform admin answering in a switched context lives in another
        # company -- a tenant term would drop the name of exactly that responder.
        .outerjoin(responder, responder.id == entry.response_by)
        .filter(
            entry.author_id == user_id,
            entry.kind == KIND_FLOOR_SUGGESTION,
            or_(
                entry.status.in_(OPEN_SUGGESTION_STATUSES),
                and_(
                    entry.status.in_(CLOSED_SUGGESTION_STATUSES),
                    last_activity >= closed_cutoff,
                    # A workbook row's sheet history is not activity: closed + untouched = hidden.
                    or_(entry.source != SOURCE_IMPORT, live_events.c.last_event_at.isnot(None)),
                ),
            ),
        )
        .with_entities(
            entry.id,
            entry.title,
            entry.status,
            entry.part_revision,
            entry.unit_number,
            entry.created_at,
            entry.response_text,
            entry.response_by,
            entry.response_on,
            Part.part_number,
            WorkOrder.work_order_number,
            responder.first_name,
            responder.last_name,
            live_events.c.responded_at,
            live_events.c.last_event_at,
        )
        .all()
    )

    show_text = response_text_allowed(user)
    built: List[_Row] = []
    for row in rows:
        responded_at = _as_datetime(row.responded_at)
        last_event_at = _as_datetime(row.last_event_at)
        activity = last_event_at or row.created_at
        has_response = bool(row.response_text) or responded_at is not None
        has_new_response = responded_at is not None and responded_at >= new_cutoff
        responder_name = (
            " ".join(part for part in (row.first_name, row.last_name) if part) or None
            if row.response_by is not None
            else None
        )
        item = MySuggestionItem(
            id=row.id,
            label=entry_label(row.id),
            title=row.title,
            status=row.status,
            part_number=row.part_number,
            part_revision=row.part_revision,
            work_order_number=row.work_order_number,
            unit_number=row.unit_number,
            created_at=row.created_at,
            has_response=has_response,
            # Withheld = the whole response snapshot is omitted (text, who, which day, exactly when);
            # has_response / has_new_response alone carry the "Engineering responded" signal.
            response_text=row.response_text if show_text else None,
            response_text_withheld=has_response and not show_text,
            response_by_name=responder_name if show_text else None,
            response_on=row.response_on if show_text else None,
            responded_at=responded_at if show_text else None,
            last_activity_at=activity,
            has_new_response=has_new_response,
        )
        built.append(_Row(item=item, sort_activity=activity))

    # New responses first, then latest activity, then id (all descending).
    built.sort(key=lambda r: (r.item.has_new_response, r.sort_activity, r.item.id), reverse=True)
    items = [r.item for r in built]
    return MySuggestionsResponse(
        items=items[:limit],
        open_count=sum(1 for i in items if i.status in OPEN_SUGGESTION_STATUSES),
        new_response_count=sum(1 for i in items if i.has_new_response),
        server_time=now,
    )


def _as_datetime(value: Any) -> Optional[datetime]:
    """An aggregate over a DateTime column; SQLite may hand back the stored string."""
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))
