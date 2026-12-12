"""Notifications for the part change log (PR 5c): the emits and the recipient resolvers.

``part_change_service`` is the one writer of the change log; it calls :func:`emit_change_event`
inside the verb's own transaction, after the entry and its immutable ``part_change_events`` row are
flushed and BEFORE the required audit row (the audit-chain lock is global and taken last). The emit
is BEST-EFFORT inside one savepoint -- the ``comment_service._emit_comment_events`` pattern: a
notification is a side signal of a person's change-log write and must never fail it, and the
notification outbox acts on the OUTERMOST transaction only, so a savepoint release hands the event
to the request's own commit and a rollback drops exactly it.

Four catalog events (``notification_catalog``, all ``Category.ENGINEERING``, none SMS-eligible):

* ``change_log.suggestion_created`` (``part_change_suggestion_created``): Admin and Manager (roles) plus
  the Engineering-grant holders (:func:`engineering_grant_holders`) -- never Supervisors (owner ruling Q5);
* ``change_log.response_posted`` (``part_change_responded``): the suggestion's author only;
* ``change_log.needs_verification`` (``part_change_recorded``): Supervisor and Quality, minus the
  author and everyone who wrote or edited the entry (:func:`change_verifiers`);
* ``change_log.verified`` (``part_change_verified``): the change's author plus the authors of the
  suggestions it implemented.

Every entry but ``suggestion_created`` declares ``roles=()`` and takes its WHOLE audience from its
resolver: the dispatcher unions ``roles`` with the resolver and drops only the actor, so a role
audience could never leave the author or an editor out. The three are also in
``notification_email_recipients.EMAIL_RECIPIENT_EXCLUDED_EVENTS``, so an admin-saved email list can
neither hijack nor widen them.

Content (``docs/NOTIFICATIONS.md`` section 11.1): the payload carries the entry label
(``change_entry_label``, the title's identifier), statuses and ids -- NEVER the description, the
title, a response, a verification note or a part number, and nothing under ``reason`` (which the
email detail line would send). The event's entity is the immutable ``part_change_event`` row, so the
five-minute delivery dedup keyed on the entity never drops a second response on one entry, and the
link (``notification_links.part_change_entry``) is chosen ABOVE the work-order fallback in
``notification_dispatch._link_for_event``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.part import Part
from app.models.part_change import (
    EVENT_EDITED,
    EVENT_RECORDED,
    KIND_ENGINEERING_CHANGE,
    KIND_FLOOR_SUGGESTION,
    STATUS_RECORDED,
    PartChangeEntry,
    PartChangeEvent,
    entry_label,
)
from app.models.user import User, UserRole
from app.services.operational_event_service import OperationalEventService

logger = logging.getLogger(__name__)

SOURCE_MODULE = "part_change_log"
# The events' entity: the immutable event row (one per verb), never the entry -- see the module docstring.
EVENT_ENTITY_TYPE = "part_change_event"

SUGGESTION_CREATED_EVENT_TYPE = "part_change_suggestion_created"
RESPONDED_EVENT_TYPE = "part_change_responded"
RECORDED_EVENT_TYPE = "part_change_recorded"
VERIFIED_EVENT_TYPE = "part_change_verified"
EVENT_TYPES = (SUGGESTION_CREATED_EVENT_TYPE, RESPONDED_EVENT_TYPE, RECORDED_EVENT_TYPE, VERIFIED_EVENT_TYPE)

SUGGESTION_CREATED_KEY = "change_log.suggestion_created"
RESPONSE_POSTED_KEY = "change_log.response_posted"
NEEDS_VERIFICATION_KEY = "change_log.needs_verification"
VERIFIED_KEY = "change_log.verified"
# Person- or exclusion-addressed: never under Admin Settings -> Email Recipients.
EMAIL_EXCLUDED_KEYS = frozenset({RESPONSE_POSTED_KEY, NEEDS_VERIFICATION_KEY, VERIFIED_KEY})

# Who is asked to verify a newly recorded change (the catalog audience, before the exclusions).
VERIFY_PROMPT_ROLES = (UserRole.SUPERVISOR, UserRole.QUALITY)

_SEVERITY = {
    SUGGESTION_CREATED_EVENT_TYPE: "warning",
    RECORDED_EVENT_TYPE: "warning",
    RESPONDED_EVENT_TYPE: "info",
    VERIFIED_EVENT_TYPE: "info",
}


def change_payload(entry: PartChangeEntry, event: PartChangeEvent, **statuses: Optional[str]) -> Dict[str, Any]:
    """The whole payload: ids, the label and statuses. Never text (module docstring)."""
    payload: Dict[str, Any] = {
        "entry_id": entry.id,
        "part_id": entry.part_id,
        "event_id": event.id,
        "change_entry_label": entry_label(entry.id),
    }
    payload.update({key: value for key, value in statuses.items() if value is not None})
    return payload


def emit_change_event(
    db: Session,
    *,
    event_type: str,
    entry: PartChangeEntry,
    event: PartChangeEvent,
    actor: Any,
    work_order_id: Optional[int] = None,
    **statuses: Optional[str],
) -> None:
    """Emit one change-log notification event, best-effort, inside one savepoint.

    ``work_order_id`` puts the event on that work order's timeline; the link still goes to the
    entry (``_link_for_event``'s part-change branch sits above the work-order fallback).
    """
    savepoint = db.begin_nested()
    try:
        emitted = OperationalEventService(db).emit_best_effort(
            company_id=entry.company_id,
            event_type=event_type,
            source_module=SOURCE_MODULE,
            entity_type=EVENT_ENTITY_TYPE,
            entity_id=event.id,
            work_order_id=work_order_id,
            user_id=getattr(actor, "id", None),
            severity=_SEVERITY.get(event_type, "info"),
            event_payload=change_payload(entry, event, **statuses),
        )
        if emitted is None:
            raise RuntimeError(f"{event_type} emit failed for {entry_label(entry.id)}")
        savepoint.commit()
    except Exception:  # noqa: BLE001 - a notification must never fail the change-log write it describes
        logger.warning(
            "part change notification skipped (best-effort): company_id=%s entry_id=%s event_type=%s",
            entry.company_id,
            entry.id,
            event_type,
            exc_info=True,
        )
        try:
            savepoint.rollback()
        except Exception:  # noqa: BLE001 - already failing; the outer transaction decides
            logger.warning("part change notification savepoint rollback failed", exc_info=True)


# --------------------------------------------------------------------------- recipient resolvers


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _live_entry(db: Session, event, company_id: int) -> Optional[PartChangeEntry]:
    """The event's entry in ``company_id`` on a live part, or None (a foreign or missing id notifies nobody)."""
    entry_id = (event.event_payload or {}).get("entry_id")
    if not _is_int(entry_id):
        return None
    return (
        db.query(PartChangeEntry)
        .join(Part, Part.id == PartChangeEntry.part_id)
        .filter(
            PartChangeEntry.id == entry_id,
            PartChangeEntry.company_id == company_id,
            Part.company_id == company_id,
            Part.is_deleted.is_(False),
        )
        .first()
    )


def _active_users(db: Session, company_id: int, user_ids: List[int]) -> List[User]:
    ids = sorted({user_id for user_id in user_ids if _is_int(user_id)})
    if not ids:
        return []
    return (
        db.query(User)
        .filter(User.company_id == company_id, User.is_active.is_(True), User.id.in_(ids))
        .order_by(User.id)
        .all()
    )


def engineering_grant_holders(db: Session, event, company_id: int) -> List[User]:
    """``suggestion_created``: the company's active users holding the Engineering grant.

    The grant column is read now, at dispatch. ``engineering_access.has_engineering_grant`` also asks
    for an interactive session in the user's own company, which describes a REQUEST, not a recipient.
    """
    if _live_entry(db, event, company_id) is None:
        return []
    return (
        db.query(User)
        .filter(User.company_id == company_id, User.is_active.is_(True), User.engineering_authorized.is_(True))
        .order_by(User.id)
        .all()
    )


def suggestion_author(db: Session, event, company_id: int) -> List[User]:
    """``response_posted``: the suggestion's author (a person; legacy initials reach nobody)."""
    entry = _live_entry(db, event, company_id)
    if entry is None or entry.kind != KIND_FLOOR_SUGGESTION or entry.author_id is None:
        return []
    return _active_users(db, company_id, [entry.author_id])


def change_verifiers(db: Session, event, company_id: int) -> List[User]:
    """``needs_verification``: active Supervisors and Quality, minus the author and every writer/editor
    (and, on a carried copy, the source's author and writers -- owner Q12, PR 10b).

    The same independence rule the verify verb enforces (``part_change_service.verify``), in SQL. An
    entry no longer ``recorded`` (verified, withdrawn or superseded before the worker ran) reaches
    nobody.
    """
    entry = _live_entry(db, event, company_id)
    if entry is None or entry.kind != KIND_ENGINEERING_CHANGE or entry.status != STATUS_RECORDED:
        return []
    writers = select(PartChangeEvent.actor_id).where(
        PartChangeEvent.company_id == company_id,
        PartChangeEvent.entry_id == entry.id,
        PartChangeEvent.kind.in_((EVENT_RECORDED, EVENT_EDITED)),
        PartChangeEvent.actor_id.isnot(None),
    )
    query = db.query(User).filter(
        User.company_id == company_id,
        User.is_active.is_(True),
        User.role.in_(list(VERIFY_PROMPT_ROLES)),
        User.id.notin_(writers),
    )
    if entry.author_id is not None:
        query = query.filter(User.id != entry.author_id)
    if entry.carried_from_entry_id is not None:
        # Owner Q12 (PR 10b): a carried copy's words are the source's, so the source's author and
        # writers are not asked to verify it either (``part_change_service.verify`` refuses them 403).
        source_writers = select(PartChangeEvent.actor_id).where(
            PartChangeEvent.company_id == company_id,
            PartChangeEvent.entry_id == entry.carried_from_entry_id,
            PartChangeEvent.kind.in_((EVENT_RECORDED, EVENT_EDITED)),
            PartChangeEvent.actor_id.isnot(None),
        )
        source_author = select(PartChangeEntry.author_id).where(
            PartChangeEntry.company_id == company_id,
            PartChangeEntry.id == entry.carried_from_entry_id,
            PartChangeEntry.author_id.isnot(None),
        )
        query = query.filter(User.id.notin_(source_writers), User.id.notin_(source_author))
    return query.order_by(User.id).all()


def change_verified_recipients(db: Session, event, company_id: int) -> List[User]:
    """``verified``: the change's author, plus the authors of the floor suggestions it implemented."""
    entry = _live_entry(db, event, company_id)
    if entry is None or entry.kind != KIND_ENGINEERING_CHANGE:
        return []
    suggesters = [
        row[0]
        for row in db.query(PartChangeEntry.author_id)
        .filter(
            PartChangeEntry.company_id == company_id,
            PartChangeEntry.implemented_by_entry_id == entry.id,
            PartChangeEntry.kind == KIND_FLOOR_SUGGESTION,
            PartChangeEntry.author_id.isnot(None),
        )
        .all()
    ]
    return _active_users(db, company_id, [entry.author_id, *suggesters])
