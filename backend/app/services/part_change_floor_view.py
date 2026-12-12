"""The "changed -- verify" badge (D19): unverified engineering changes as the SHOP FLOOR sees them.

One batched, read-only view builder, in the ``material_tie_view`` mould. The kiosk queue, the held
list, ``GET /shop-floor/my-active-job`` and the operation documents read all ask the same question
of a page of operations -- *has the part on this bench changed since someone last saw it built?* --
and it is answered here once, so the queue card, the running-job panel and the viewer's tab chip
can never disagree.

**This module is a PURE READ. It has no write path and must never grow one.** No ``AuditService``,
no event, no reconcile: a poll is not an actor. It reads ``part_change_entries`` (and, inside that
same SELECT, two correlated subqueries over ``part_change_events``); the writer of those tables is
``part_change_service`` and nothing here imports one of its verbs.

What flags
----------
An entry flags an operation when ALL of these hold:

* ``kind == 'engineering_change'`` and ``status`` is ``recorded`` or ``needs_reconfirmation``. A
  floor suggestion never flags. ``verified`` clears it for EVERY unit, the later ones included
  (owner Q8: the first verification is the one that counts -- verification is one state on the
  entry, not a per-unit record); ``withdrawn`` and ``superseded`` clear it.
* ``recorded`` is revision-blind: it flags every live job that matches below. ``needs_reconfirmation``
  (the part moved to a new revision since, PR 11) flags ONLY an old-revision job -- released (or,
  legacy, created) before the revision change; a draft never -- and only until it is verified on one
  such job (then on none). That is ``part_change_era``'s rule, the one the verify verb reads too
  (unit change log PR 13). An entry with no carry event fails closed and flags nothing.
* It is about something this operation builds -- the SAME places ``part_change_service.verify``
  accepts, so a badge is never shown on a job that could not clear it:

  - a whole-unit change (no component, no nest) on the work order's part flags every operation of
    that work order (target ``drawing``);
  - a component change on the work order's part flags the operations that build that component and
    the main-chain operations (no component: assembly is where the change lands on the unit), never
    an operation building ANOTHER component (target ``drawing``);
  - a component change flags every operation of a work order whose part IS that component (the
    component built on its own job) (target ``drawing``);
  - a nest change (``laser_nest_id`` / ``laser_nest_revision_id``) flags only the operation whose
    ACTIVE nest is that nest (target ``nest``) -- never by part, so a part-less laser work order is
    reached and a parent work order is not double-flagged. A nest a re-import deleted
    (``laser_nest_id`` SET NULL) names no live program and flags nothing.

* Scope: ``all_units`` flags every matching work order; ``this_unit_only`` only the one whose unit
  number matches (the verify verb's own case- and space-insensitive comparison).
* The work order was not finished before the change was recorded (``actual_end < created_at``):
  that unit was built before the change and verify refuses it (422), so it is not flagged either.

Owner Q7: only a recorded entry flags the floor -- a bare CAD upload with no entry does not.
(``recorded`` here is "written in the log"; a ``needs_reconfirmation`` entry was written too.)

What rides to the floor (owner Q4)
----------------------------------
Label + title, never the description: the queue is read by a crew-STATION principal (an
unattended, PIN-unlocked tablet), and the title is the one short line written to say what changed.
The rest of a flag is ids and identifiers -- the find number and the component's part number --
a closed-vocabulary scope / target / ``status`` (``recorded`` | ``needs_reconfirmation``), the
``revision`` the change was recorded at, the entry ``version`` (so the single-operator kiosk can call
the existing verify verb, owner Q2) and the date the change happened (``recorded_on``).

Query budget
------------
:func:`unverified_changes_for_operations` issues EXACTLY ONE SELECT for a page of operations, and
none for an empty page or a page with nothing to match on. It takes the already-loaded operations
(``work_order`` and ``laser_nest`` eager-loaded by every caller) and must never touch a lazy
relationship inside its loops; the component's part number comes from an outer join in that same
SELECT, and a ``needs_reconfirmation`` entry's carry instant and "verified on an old job since"
from two correlated, tenant-scoped subqueries in it (never a second statement).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, joinedload

from app.db.tenant_filter import tenant_query
from app.models.part import Part
from app.models.part_change import (
    KIND_ENGINEERING_CHANGE,
    SCOPE_THIS_UNIT_ONLY,
    STATUS_NEEDS_RECONFIRMATION,
    STATUS_RECORDED,
    PartChangeEntry,
    entry_label,
)
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.laser_nest_service import active_laser_nest
from app.services.part_change_era import (
    carry_at_expr,
    naive_utc,
    needs_reconfirmation_flags,
    old_job_verified_expr,
)
from app.services.part_change_service import same_unit

# Which viewer tab the badge belongs on.
TARGET_DRAWING = "drawing"
TARGET_NEST = "nest"

# The statuses that can flag (``part_change_era`` narrows the second to old-revision jobs).
FLAGGING_STATUSES = (STATUS_RECORDED, STATUS_NEEDS_RECONFIRMATION)


@dataclass(frozen=True)
class FloorChangeFlag:
    """One unverified engineering change, as an operator's screen may show it. No description."""

    entry_id: int
    # The part whose log holds the entry (the parent assembly for a component change). Lets the
    # office link open the entry on the right part, and gives the export-control redactor the
    # entry's own ``part_id`` link, not only the component's number.
    part_id: int
    label: str
    title: Optional[str]
    scope: str
    target: str
    version: int
    find_number: Optional[str]
    component_part_number: Optional[str]
    # The date the change happened (the entry's ``occurred_on``), not an instant.
    recorded_on: Optional[date]
    # ``recorded`` or ``needs_reconfirmation`` (an old-revision job; PR 13). Closed vocabulary.
    status: str = STATUS_RECORDED
    # The part revision the change was recorded at (``entry.part_revision``); null on some legacy rows.
    revision: Optional[str] = None

    def as_payload(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "part_id": self.part_id,
            "label": self.label,
            "title": self.title,
            "scope": self.scope,
            "target": self.target,
            "version": self.version,
            "find_number": self.find_number,
            "component_part_number": self.component_part_number,
            "recorded_on": self.recorded_on.isoformat() if self.recorded_on else None,
            "status": self.status,
            "revision": self.revision,
        }


def flags_payload(flags: Optional[Sequence[FloorChangeFlag]]) -> List[dict]:
    """The ``engineering_changes`` list a floor payload carries; ``[]`` when nothing is unverified."""
    return [flag.as_payload() for flag in flags or ()]


def _naive_utc(value: datetime) -> datetime:
    return naive_utc(value)


def _finished_before(actual_end: Optional[datetime], created_at: Optional[datetime]) -> bool:
    """``actual_end < created_at``, both read as UTC. The columns are naive UTC, but this runs on every
    floor poll, so a tz-aware value in a live session must not turn the read into a 500."""
    if actual_end is None or created_at is None:
        return False
    return _naive_utc(actual_end) < _naive_utc(created_at)


def _is_nest_entry(entry: PartChangeEntry) -> bool:
    return entry.laser_nest_id is not None or entry.laser_nest_revision_id is not None


def flag_target(
    entry: PartChangeEntry,
    work_order: WorkOrder,
    *,
    component_part_id: Optional[int],
    nest_id: Optional[int],
    carry_at: Optional[datetime] = None,
    verified_since: bool = False,
) -> Optional[str]:
    """Where ``entry`` flags one operation (``drawing`` / ``nest``), or None. Pure; see the module docstring.

    ``component_part_id`` is the operation's component (None on a main-chain operation) and
    ``nest_id`` its ACTIVE laser nest's id (None without one). ``carry_at`` / ``verified_since`` are
    the entry's era facts (``part_change_era``), read only for a ``needs_reconfirmation`` entry: with
    no ``carry_at`` it flags nothing (fail closed).
    """
    if entry.kind != KIND_ENGINEERING_CHANGE or entry.status not in FLAGGING_STATUSES:
        return None
    if entry.status == STATUS_NEEDS_RECONFIRMATION and not needs_reconfirmation_flags(
        entry, carry_at, verified_since, work_order
    ):
        return None
    if entry.scope == SCOPE_THIS_UNIT_ONLY and not same_unit(entry.unit_number, work_order.unit_number):
        return None
    if _finished_before(work_order.actual_end, entry.created_at):
        return None
    if _is_nest_entry(entry):
        return TARGET_NEST if nest_id is not None and entry.laser_nest_id == nest_id else None
    wo_part_id = work_order.part_id
    if wo_part_id is None:
        return None
    if entry.component_part_id is None:
        return TARGET_DRAWING if entry.part_id == wo_part_id else None
    if entry.component_part_id == wo_part_id:
        return TARGET_DRAWING
    if entry.part_id == wo_part_id and component_part_id in (None, entry.component_part_id):
        return TARGET_DRAWING
    return None


class _Candidate(NamedTuple):
    """One candidate: the entry, its component's part number and its era facts (all from the same SELECT)."""

    entry: PartChangeEntry
    component_part_number: Optional[str]
    carry_at: Optional[datetime]
    verified_since: bool


def _match(
    candidate: _Candidate, work_order: WorkOrder, *, component_part_id: Optional[int], nest_id: Optional[int]
) -> Optional[str]:
    return flag_target(
        candidate.entry,
        work_order,
        component_part_id=component_part_id,
        nest_id=nest_id,
        carry_at=candidate.carry_at,
        verified_since=candidate.verified_since,
    )


def _candidate_entries(db: Session, company_id: int, part_ids: Set[int], nest_ids: Set[int]) -> List[_Candidate]:
    """The ONE read: recorded and needs-reconfirmation engineering changes that could match these parts /
    nests, each with its component's part number via an outer join and its era facts via two correlated
    subqueries over ``part_change_events`` (no second query). Tenant-scoped on every table.

    A ``needs_reconfirmation`` entry already verified on an old job since its revision change, or with
    no carry event at all, flags no job, so it is dropped here, before per-job matching."""
    clauses = []
    if part_ids:
        wanted = sorted(part_ids)
        clauses.append(PartChangeEntry.part_id.in_(wanted))
        clauses.append(PartChangeEntry.component_part_id.in_(wanted))
    if nest_ids:
        clauses.append(PartChangeEntry.laser_nest_id.in_(sorted(nest_ids)))
    if not clauses:
        return []
    rows = (
        tenant_query(db, PartChangeEntry, company_id)
        .outerjoin(
            Part,
            and_(Part.id == PartChangeEntry.component_part_id, Part.company_id == company_id),
        )
        .add_columns(Part.part_number, carry_at_expr(company_id), old_job_verified_expr(company_id))
        .filter(
            PartChangeEntry.kind == KIND_ENGINEERING_CHANGE,
            PartChangeEntry.status.in_(FLAGGING_STATUSES),
            or_(*clauses),
        )
        .order_by(PartChangeEntry.id)
        .all()
    )
    candidates: List[_Candidate] = []
    for row in rows:
        candidate = _Candidate(row[0], row[1], row[2], bool(row[3]))
        if candidate.entry.status == STATUS_NEEDS_RECONFIRMATION and (
            candidate.carry_at is None or candidate.verified_since
        ):
            continue
        candidates.append(candidate)
    return candidates


def _flag(candidate: _Candidate, target: str) -> FloorChangeFlag:
    entry, component_part_number = candidate.entry, candidate.component_part_number
    return FloorChangeFlag(
        entry_id=entry.id,
        part_id=entry.part_id,
        label=entry_label(entry.id),
        title=entry.title,
        scope=entry.scope,
        target=target,
        version=entry.version,
        find_number=entry.find_number,
        component_part_number=component_part_number,
        recorded_on=entry.occurred_on,
        status=entry.status,
        revision=entry.part_revision,
    )


def _nest_id(operation: WorkOrderOperation) -> Optional[int]:
    nest = active_laser_nest(operation)
    return nest.id if nest is not None else None


def unverified_changes_for_operations(
    db: Session, *, company_id: int, operations: Iterable[Optional[WorkOrderOperation]]
) -> Dict[int, List[FloorChangeFlag]]:
    """Unverified engineering changes for these operations, ``{operation_id: [flag, ...]}``. Read-only.

    Only flagged operations get a key (``flags.get(op.id)`` is falsy otherwise). Flags are ordered
    by entry id, oldest first, so the chip order is stable across polls. ``None`` entries and
    operations without a loaded work order are skipped. An empty page makes no query; any other
    page makes exactly one, scoped to ``company_id`` -- the ACTIVE company (or a station's own
    company), never ``current_user.company_id``.
    """
    seen: Set[int] = set()
    probes = []
    part_ids: Set[int] = set()
    nest_ids: Set[int] = set()
    for operation in operations:
        if operation is None or operation.id is None or operation.id in seen:
            continue
        work_order = operation.work_order
        if work_order is None:
            continue
        seen.add(operation.id)
        nest_id = _nest_id(operation)
        probes.append((operation, work_order, nest_id))
        if work_order.part_id is not None:
            part_ids.add(work_order.part_id)
        if nest_id is not None:
            nest_ids.add(nest_id)
    if not probes:
        return {}
    candidates = _candidate_entries(db, company_id, part_ids, nest_ids)
    if not candidates:
        return {}
    flags: Dict[int, List[FloorChangeFlag]] = {}
    for operation, work_order, nest_id in probes:
        for candidate in candidates:
            target = _match(candidate, work_order, component_part_id=operation.component_part_id, nest_id=nest_id)
            if target is not None:
                flags.setdefault(operation.id, []).append(_flag(candidate, target))
    return flags


def split_by_target(flags: Optional[Sequence[FloorChangeFlag]]) -> Dict[str, List[dict]]:
    """``{"drawing": [...], "nest": [...]}`` for the doc viewer's per-tab chip."""
    result: Dict[str, List[dict]] = {TARGET_DRAWING: [], TARGET_NEST: []}
    for flag in flags or ():
        result[flag.target].append(flag.as_payload())
    return result


def _work_order_matches(
    db: Session, company_id: int, work_order: WorkOrder, operations: Sequence[WorkOrderOperation]
) -> List[Tuple[_Candidate, str]]:
    """Every unverified change that flags ANY of ``work_order``'s operations, or the work order itself
    (a job with no operations yet still shows a whole-unit change), once each, oldest first, with the
    tab of its first match. One query."""
    nest_ids = {nest_id for nest_id in (_nest_id(op) for op in operations) if nest_id is not None}
    part_ids = {work_order.part_id} if work_order.part_id is not None else set()
    candidates = _candidate_entries(db, company_id, part_ids, nest_ids)
    # The work order as a main-chain probe, plus each operation as itself.
    probes = [(None, None)] + [(op.component_part_id, _nest_id(op)) for op in operations]
    matched: List[Tuple[_Candidate, str]] = []
    for candidate in candidates:
        for component, nest in probes:
            target = _match(candidate, work_order, component_part_id=component, nest_id=nest)
            if target is not None:
                matched.append((candidate, target))
                break
    return matched


def work_order_change_flags(
    db: Session, *, company_id: int, work_order: WorkOrder, operations: Sequence[WorkOrderOperation]
) -> List[FloorChangeFlag]:
    """The work order's flags, deduped by entry (``GET /work-orders/{id}``'s ``engineering_changes``).
    ``operations`` are the work order's already-loaded operations (with their nests). One query."""
    return [
        _flag(candidate, target) for candidate, target in _work_order_matches(db, company_id, work_order, operations)
    ]


def unverified_entries_for_work_order(db: Session, *, company_id: int, work_order: WorkOrder) -> List[PartChangeEntry]:
    """The office chip's read (``GET /part-change-log/work-orders/{id}/unverified``): the full entries.

    Two tenant-scoped reads (the operations with their nests, then the entries with their era facts
    in that one SELECT), so a ``needs_reconfirmation`` entry is listed only on an old-revision job,
    exactly where the verb accepts it. Pure read.
    """
    operations = (
        tenant_query(db, WorkOrderOperation, company_id)
        .options(joinedload(WorkOrderOperation.laser_nest))
        .filter(WorkOrderOperation.work_order_id == work_order.id)
        .all()
    )
    return [candidate.entry for candidate, _ in _work_order_matches(db, company_id, work_order, operations)]
