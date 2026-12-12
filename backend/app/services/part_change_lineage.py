"""Where a change-log entry came from: its re-confirmation chain and the carried source behind it (PR 10b).

Two links say an entry's words were first written on another entry:

* ``carried_from_entry_id`` -- a COPY carry wrote (``part_change_carry_service.carry_to_same_as``);
* a RE-CONFIRMATION -- ``part_change_service.reconfirm`` (``still_needed``) writes a replacement with
  ``carried_from_entry_id`` NULL (the carried-from unique index allows one copy per member, and the
  original copy still holds it), marking the step with two records: the replacement's ``recorded``
  event names ``reconfirmed_from_entry_id``, and the ancestor names the replacement in
  ``superseded_by_entry_id`` and carries a ``reconfirmed`` / ``still_needed`` event.

So a re-confirmed copy is still a copy: the change it records is still the source's change, and the
source's writers still wrote its words. Every rule that asks "is this a copy, and of what?" --
the carry's copy-source refusal (owner Q2a), its one-copy-per-member probe (Q2b) and the verify
independence rule with its three mirrors (Q12) -- reads it through :func:`carried_source_id`, never
the entry's own column alone.

Models and ``tenant_query`` only, so the notification module and the operations inbox can import it
without a cycle through ``part_change_service``. Every read is tenant-scoped.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set

from sqlalchemy import exists
from sqlalchemy.orm import Session, aliased

from app.db.tenant_filter import tenant_query
from app.models.part_change import (
    EVENT_EDITED,
    EVENT_RECONFIRMED,
    EVENT_RECORDED,
    KIND_ENGINEERING_CHANGE,
    PartChangeEntry,
    PartChangeEvent,
)

RECONFIRM_DECISION_STILL_NEEDED = "still_needed"
# How far back a re-confirmation chain is walked (one revision change per hop; a cycle guard too).
# PR 11 (owner Q10, 2026-12-11): every revision change now adds a hop for each re-confirmed change, so
# the bound is 100 -- one change re-confirmed across many drawing revisions must not fall off the walk
# and be carried twice.
CHAIN_MAX_HOPS = 100


def reconfirm_chain(db: Session, company_id: int, entry: PartChangeEntry) -> List[PartChangeEntry]:
    """``entry`` plus its RE-CONFIRMATION ancestors (owner Q2b), newest first.

    An ancestor A of S counts only when S's ``recorded`` event says it was re-confirmed from A AND A
    names S as its replacement AND A carries a ``reconfirmed`` / ``still_needed`` event (``reconfirm``'s
    marks). A manual supersede names a DIFFERENT change and never joins the chain. Bounded, with a
    cycle guard; tenant-scoped.
    """
    chain = [entry]
    seen = {entry.id}
    current = entry
    for _ in range(CHAIN_MAX_HOPS):
        recorded = (
            tenant_query(db, PartChangeEvent, company_id)
            .filter(PartChangeEvent.entry_id == current.id, PartChangeEvent.kind == EVENT_RECORDED)
            .order_by(PartChangeEvent.id)
            .first()
        )
        ancestor_id = (recorded.changes or {}).get("reconfirmed_from_entry_id") if recorded is not None else None
        if not isinstance(ancestor_id, int) or ancestor_id in seen:
            break
        ancestor = (
            tenant_query(db, PartChangeEntry, company_id)
            .filter(PartChangeEntry.id == ancestor_id, PartChangeEntry.superseded_by_entry_id == current.id)
            .first()
        )
        if ancestor is None:
            break
        still_needed = (
            tenant_query(db, PartChangeEvent, company_id)
            .filter(
                PartChangeEvent.entry_id == ancestor.id,
                PartChangeEvent.kind == EVENT_RECONFIRMED,
                PartChangeEvent.decision == RECONFIRM_DECISION_STILL_NEEDED,
            )
            .first()
        )
        if still_needed is None:
            break
        chain.append(ancestor)
        seen.add(ancestor.id)
        current = ancestor
    return chain


def carried_source_id(
    db: Session, company_id: int, entry: PartChangeEntry, *, chain: Optional[List[PartChangeEntry]] = None
) -> Optional[int]:
    """The entry a copy was carried from, read through the re-confirmation chain; None when not a copy.

    The entry's own ``carried_from_entry_id`` when set; otherwise the first ancestor in its
    re-confirmation chain that is a copy names it. Pass ``chain`` when the caller already walked it.
    """
    if entry.carried_from_entry_id is not None:
        return entry.carried_from_entry_id
    for ancestor in (chain if chain is not None else reconfirm_chain(db, company_id, entry))[1:]:
        if ancestor.carried_from_entry_id is not None:
            return ancestor.carried_from_entry_id
    return None


def source_writer_ids(db: Session, company_id: int, source_id: int) -> Set[int]:
    """Who wrote entry ``source_id``: its author and everyone with a ``recorded`` / ``edited`` event on it.

    Owner Q12 (PR 10b): none of them may verify a COPY carried from it -- the copy's words are theirs.
    Tenant-scoped. The same set ``part_change_service.verify``, ``part_change_notifications.change_verifiers``,
    the operations inbox and the detail's ``carried_from_writer_ids`` use.
    """
    author = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.id == source_id)
        .with_entities(PartChangeEntry.author_id)
        .scalar()
    )
    actors = {
        row[0]
        for row in tenant_query(db, PartChangeEvent, company_id)
        .filter(
            PartChangeEvent.entry_id == source_id,
            PartChangeEvent.kind.in_((EVENT_RECORDED, EVENT_EDITED)),
            PartChangeEvent.actor_id.isnot(None),
        )
        .with_entities(PartChangeEvent.actor_id)
        .all()
    }
    if author is not None:
        actors.add(author)
    return actors


def carried_source_writer_ids(db: Session, company_id: int, entry: PartChangeEntry) -> Set[int]:
    """The writers of the source ``entry`` was carried from (through its re-confirmation chain), or empty."""
    source_id = carried_source_id(db, company_id, entry)
    return source_writer_ids(db, company_id, source_id) if source_id is not None else set()


def reconfirmed_copies_written_by(db: Session, company_id: int, user_id: int, statuses: Iterable[str]) -> Set[int]:
    """Ids of engineering changes in ``statuses`` whose own ``carried_from_entry_id`` is NULL but that are
    re-confirmed copies of a source ``user_id`` wrote -- the rows the operations inbox's SQL rule
    (which reads the column) cannot see. Only re-confirmation replacements are candidates (some entry
    names them in ``superseded_by_entry_id``), so this stays a handful of rows.
    """
    ancestor = aliased(PartChangeEntry)
    candidates = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(
            PartChangeEntry.kind == KIND_ENGINEERING_CHANGE,
            PartChangeEntry.status.in_(list(statuses)),
            PartChangeEntry.carried_from_entry_id.is_(None),
            exists().where(ancestor.company_id == company_id, ancestor.superseded_by_entry_id == PartChangeEntry.id),
        )
        .all()
    )
    writers: Dict[int, Set[int]] = {}
    excluded: Set[int] = set()
    for candidate in candidates:
        source_id = carried_source_id(db, company_id, candidate)
        if source_id is None:
            continue
        if source_id not in writers:
            writers[source_id] = source_writer_ids(db, company_id, source_id)
        if user_id in writers[source_id]:
            excluded.add(candidate.id)
    return excluded
