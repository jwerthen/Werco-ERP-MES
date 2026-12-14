"""Which jobs were built at a change's OLD revision (unit change log PR 13): the era rule.

A revision bump moves every open all-units engineering change on the part from ``recorded`` to
``needs_reconfirmation`` (PR 11, ``part_change_service.carry_forward_for_new_revision``): engineering
must now decide whether the change still holds on the NEW drawing. Jobs already released onto the
OLD drawing are still being built, though, and the change applies to them exactly as it did. So a
``needs_reconfirmation`` change still flags -- and may still be verified on -- an OLD-revision job,
and only that:

* **The carry instant** (``carry_at``) is the ``created_at`` of the entry's ``status_changed`` event
  from ``recorded`` to ``needs_reconfirmation`` -- the event the bump wrote, never the
  ``part_revisions`` row (the carry takes its own clock a moment after that row's). Every
  ``needs_reconfirmation`` entry has exactly one such event; ``min()`` is read so a future second one
  could never break a board. Both event shapes count: the PR 11 one and the older customer-revision
  one, which names only ``new_part_revision``.
* **A work order is old-revision** when its era anchor is before ``carry_at``: ``released_at`` when
  stamped; for a non-draft legacy row with no release record, ``created_at``. A DRAFT is never
  old-revision -- it has not been authorized and will be released onto the new drawing (and release
  re-stamps ``released_at``, so a job sent back to draft and re-released after the bump is new work).
  Time stands in for the revision the job was built from, which no work-order column records.
  A RELEASED job whose part was changed (``work_order_part_change_service``, which moves
  ``part_id`` and never ``released_at``) is judged against its NEW part's changes by its ORIGINAL
  release instant: a change carried on the new part after that release still flags it. That is the
  conservative reading (the floor is asked to look), and a draft -- the change verb's main case --
  is never old-revision either way.
* **One old-job verification clears it everywhere** (owner Q4): a ``verified`` event with
  ``from_status = needs_reconfirmation`` -- a shape only ``part_change_service.verify`` writes, and
  only for this case -- takes the change off every old-revision job. No clock comparison is needed.
* **No carry event** (impossible today) fails closed: no flag, and verify refuses.

The floor view (``part_change_floor_view``) evaluates the two SQL expressions inside its ONE SELECT;
the verify verb evaluates the same expressions for its one entry, so the badge and the verb read one
definition. Comparisons go through :func:`naive_utc`: a tz-aware value in a live session must never
turn a floor poll or the verb into a 500.

Models and ``tenant_query`` only (the ``part_change_lineage`` posture), so both
``part_change_floor_view`` and ``part_change_service`` import it at module top with no cycle. Pure:
no write path, no audit, no event.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, NamedTuple, Optional

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.part_change import (
    EVENT_STATUS_CHANGED,
    EVENT_VERIFIED,
    STATUS_NEEDS_RECONFIRMATION,
    STATUS_RECORDED,
    PartChangeEntry,
    PartChangeEvent,
)
from app.models.work_order import WorkOrder, WorkOrderStatus


def naive_utc(value: datetime) -> datetime:
    """``value`` as naive UTC (the columns are naive UTC; a tz-aware value is converted, never compared raw)."""
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo is not None else value


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status))


def era_anchor(work_order: WorkOrder) -> Optional[datetime]:
    """When ``work_order`` was committed to a drawing: ``released_at``, else (a non-draft row with no
    release record) ``created_at``; None for a draft, which is never old-revision work."""
    if _status_value(work_order.status) == WorkOrderStatus.DRAFT.value:
        return None
    if work_order.released_at is not None:
        return naive_utc(work_order.released_at)
    if work_order.created_at is not None:
        return naive_utc(work_order.created_at)
    return None


def is_old_revision_work_order(work_order: WorkOrder, carry_at: Optional[datetime]) -> bool:
    """True when ``work_order`` was released (or, legacy, created) before the revision change at ``carry_at``."""
    if carry_at is None:
        return False
    anchor = era_anchor(work_order)
    return anchor is not None and anchor < naive_utc(carry_at)


def needs_reconfirmation_flags(
    entry: PartChangeEntry, carry_at: Optional[datetime], verified_since: bool, work_order: WorkOrder
) -> bool:
    """The era half of the floor rule for a ``needs_reconfirmation`` entry: not yet verified on an
    old job since the revision change, and ``work_order`` is old-revision. The link rules (part,
    component, nest, finished-before) are the floor view's and apply on top."""
    if entry.status != STATUS_NEEDS_RECONFIRMATION or verified_since:
        return False
    return is_old_revision_work_order(work_order, carry_at)


def carry_at_expr(company_id: int):
    """Correlated scalar subquery: the entry's carry instant (NULL without a carry event). Tenant-scoped."""
    return (
        select(func.min(PartChangeEvent.created_at))
        .where(
            PartChangeEvent.company_id == company_id,
            PartChangeEvent.entry_id == PartChangeEntry.id,
            PartChangeEvent.kind == EVENT_STATUS_CHANGED,
            PartChangeEvent.from_status == STATUS_RECORDED,
            PartChangeEvent.to_status == STATUS_NEEDS_RECONFIRMATION,
        )
        .correlate(PartChangeEntry)
        .scalar_subquery()
    )


def carry_event_id_expr(company_id: int):
    """Correlated scalar subquery: the id of the entry's (first) carry event, NULL without one."""
    return (
        select(PartChangeEvent.id)
        .where(
            PartChangeEvent.company_id == company_id,
            PartChangeEvent.entry_id == PartChangeEntry.id,
            PartChangeEvent.kind == EVENT_STATUS_CHANGED,
            PartChangeEvent.from_status == STATUS_RECORDED,
            PartChangeEvent.to_status == STATUS_NEEDS_RECONFIRMATION,
        )
        .order_by(PartChangeEvent.created_at, PartChangeEvent.id)
        .limit(1)
        .correlate(PartChangeEntry)
        .scalar_subquery()
    )


def old_job_verified_expr(company_id: int):
    """Correlated EXISTS: the entry was verified on an old-revision job since its revision change
    (a ``verified`` event from ``needs_reconfirmation``). Tenant-scoped."""
    return (
        exists()
        .where(
            PartChangeEvent.company_id == company_id,
            PartChangeEvent.entry_id == PartChangeEntry.id,
            PartChangeEvent.kind == EVENT_VERIFIED,
            PartChangeEvent.from_status == STATUS_NEEDS_RECONFIRMATION,
        )
        .correlate(PartChangeEntry)
    )


class EntryEra(NamedTuple):
    """One entry's era facts, read by the verify verb."""

    carry_at: Optional[datetime]
    carry_event_id: Optional[int]
    verified_since: bool


def entry_era(db: Session, company_id: int, entry_id: int) -> EntryEra:
    """The same expressions the floor view reads, evaluated for one entry in one tenant-scoped SELECT.
    The verb calls it AFTER locking the entry, so two concurrent old-job verifies serialize on it."""
    row = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.id == entry_id)
        .with_entities(carry_at_expr(company_id), carry_event_id_expr(company_id), old_job_verified_expr(company_id))
        .first()
    )
    if row is None:
        return EntryEra(None, None, False)
    return EntryEra(row[0], row[1], bool(row[2]))


def revision_phrase(revision: Optional[str]) -> str:
    """``rev A``, or a neutral phrase for a legacy row with no recorded revision."""
    return f"rev {revision}" if revision else "its recorded revision"
