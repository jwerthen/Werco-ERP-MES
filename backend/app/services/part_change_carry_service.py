"""Carry a recorded engineering change to the same-as parts (unit change log PR 10b, migration 146).

``POST /part-change-log/{entry_id}/carry``. A same-as group (PR 10a) says two parts are the same
physical item on different units, so a change recorded against one usually applies to the others.
This verb copies ONE recorded change to the other members a person picks, each copy recorded on the
unit (assembly) the person picked for it, with ``carried_from_entry_id`` naming the source. Each copy
is its own record, born ``recorded`` and verified per unit (D4); nothing cascades from the source
later, and nothing is bumped.

It lives beside :mod:`app.services.part_change_service` (which remains the one place the rows and
events are shaped -- ``_record_event``, ``_snapshot``, ``log_entry_carried``) only because it reads
:mod:`app.services.part_same_as_service` and :mod:`app.services.bom_revision_service`, both of which
import that module.

Order (every refusal is raised before the first insert; the whole carry is one transaction):

1. gates, before anything is read: an API token 403 ``API_TOKEN_PART_CHANGE``, any non-person 403, a
   badge-only session 403, then Admin / Manager or the Engineering grant (owner Q7);
2. the body: a non-blank reason, no part listed twice (422);
3. one UNLOCKED tenant-scoped read of the source for its part / component (404);
4. the row locks: every part involved -- the source's part and component, each target, each unit --
   ``FOR UPDATE`` one at a time in ascending id order, read through the tombstone (404 for an id that
   is not the company's), THEN the source entry. Parts before entries is the ``reconfirm`` /
   ``create_customer_revision`` order, and 10a's link / unlink lock their parts in ascending id too,
   so no lock cycle;
5. the probes, against the locked rows (source, then each target in request order);
6. the copies (row, ``recorded`` event, notification), every link flushed;
7. one REQUIRED audit row per copy, last (the audit-chain lock is global).

A target that is inactive or soft-deleted, or whose unit is, is SKIPPED (owner Q1); one that
already has a copy of this change -- or of an entry earlier in its RE-CONFIRMATION chain -- is
``already_carried`` (owner Q2b, Q5: whatever that copy's status). Neither writes anything. Every other
problem refuses the whole call. Two carries that race past the locks (SQLite ignores ``FOR UPDATE``)
meet ``uq_part_change_entries_company_carried_from``; the router rolls back and re-runs the verb once.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.bom import BOMItem
from app.models.document import Document
from app.models.engineering_change import EngineeringChangeOrder
from app.models.part import Part
from app.models.part_change import (
    EVENT_RECONFIRMED,
    EVENT_RECORDED,
    KIND_ENGINEERING_CHANGE,
    SCOPE_ALL_UNITS,
    SOURCE_APP,
    STATUS_RECORDED,
    STATUS_VERIFIED,
    PartChangeEntry,
    PartChangeEvent,
    entry_label,
)
from app.models.work_order import WorkOrder
from app.schemas.part_change import PartChangeCarryRequest
from app.services import part_change_notifications as notifications
from app.services import part_change_service as change_log
from app.services.audit_service import AuditService
from app.services.bom_revision_service import active_bom
from app.services.company_time import company_today
from app.services.document_access import visible_document_ids
from app.services.part_same_as_service import member_part_ids

OUTCOME_CREATED = "created"
OUTCOME_ALREADY_CARRIED = "already_carried"
OUTCOME_SKIPPED_INACTIVE = "skipped_inactive"
OUTCOME_SKIPPED_DELETED = "skipped_deleted"

CARRYABLE_STATUSES = frozenset({STATUS_RECORDED, STATUS_VERIFIED})
# How far back the re-confirmation chain is walked (a customer revision per hop; a cycle guard too).
CHAIN_MAX_HOPS = 20
# Source links a copy never takes (owner Q3): disclosed on the copy's ``recorded`` event when the source had one.
NOT_CARRIED_FIELDS = (
    "laser_nest_id",
    "laser_nest_revision_id",
    "work_order_id",
    "unit_number",
    "component_part_revision_id",
)

DUPLICATE_TARGET_DETAIL = "Each part may be listed once."
THIS_UNIT_ONLY_DETAIL = "{label} applies only to unit {unit}; a this-unit-only change is not carried to other parts."
COPY_SOURCE_DETAIL = "{label} is itself a copy carried from {source}. Carry {source} instead."
NOT_GROUPED_DETAIL = "{label} is not on a part in a same-as group, so there is nothing to carry it to."
TARGET_IS_SOURCE_DETAIL = "{part} is the part this change is on. Pick another part of its same-as group."
NOT_A_MEMBER_DETAIL = "{part} is not in {member}'s same-as group."
UNIT_IS_SOURCE_DETAIL = "{unit} is the unit this change was recorded on. Pick the unit that builds {part}."
NO_ACTIVE_BOM_DETAIL = "{unit} has no active BOM, so it does not build {part}. Pick the unit that builds {part}."
NOT_ON_ACTIVE_BOM_DETAIL = "{unit}'s active BOM does not list {part}. Pick the unit that builds {part}."
UNIT_REVISION_DETAIL = "Set {unit}'s revision before carrying a change to it."


class CarryOutcome(NamedTuple):
    """One target's result (the router turns it into ``PartChangeCarryOutcome``)."""

    component_part_id: int
    unit_part_id: int
    outcome: str
    entry: Optional[PartChangeEntry] = None
    existing_unit_part_id: Optional[int] = None
    dropped_links: Tuple[str, ...] = ()
    ambiguous_bom_line: bool = False
    verifiable_now: Optional[bool] = None


class CarryResult(NamedTuple):
    source: PartChangeEntry
    outcomes: List[CarryOutcome]
    part_numbers: Dict[int, str]


class _Plan(NamedTuple):
    target: Part
    unit: Part
    revision: str
    bom_item_id: Optional[int]
    find_number: Optional[str]
    ambiguous: bool


def _lock_parts(db: Session, company_id: int, part_ids: Set[int]) -> Dict[int, Part]:
    """Row-lock every part, one at a time in ascending id (the 10a order), through the tombstone (404)."""
    locked: Dict[int, Part] = {}
    for part_id in sorted(part_ids):
        part = (
            tenant_query(db, Part, company_id).filter(Part.id == part_id).with_for_update().populate_existing().first()
        )
        if part is None:
            raise HTTPException(status_code=404, detail=change_log.PART_NOT_FOUND)
        locked[part_id] = part
    return locked


def _skip(part: Part) -> Optional[str]:
    if part.is_deleted:
        return OUTCOME_SKIPPED_DELETED
    if not part.is_active:
        return OUTCOME_SKIPPED_INACTIVE
    return None


def _reconfirm_chain(db: Session, company_id: int, source: PartChangeEntry) -> List[int]:
    """The source plus its RE-CONFIRMATION ancestors (owner Q2b), newest first.

    An ancestor A of S counts only when S's ``recorded`` event says it was re-confirmed from A AND A
    names S as its replacement (``reconfirm``'s two marks). A manual supersede names a DIFFERENT change
    and never joins the chain. Bounded, with a cycle guard; tenant-scoped.
    """
    chain = [source.id]
    current = source
    for _ in range(CHAIN_MAX_HOPS):
        recorded = (
            tenant_query(db, PartChangeEvent, company_id)
            .filter(PartChangeEvent.entry_id == current.id, PartChangeEvent.kind == EVENT_RECORDED)
            .order_by(PartChangeEvent.id)
            .first()
        )
        ancestor_id = (recorded.changes or {}).get("reconfirmed_from_entry_id") if recorded is not None else None
        if not isinstance(ancestor_id, int) or ancestor_id in chain:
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
                PartChangeEvent.decision == change_log.RECONFIRM_DECISION_STILL_NEEDED,
            )
            .first()
        )
        if still_needed is None:
            break
        chain.append(ancestor.id)
        current = ancestor
    return chain


def _existing_copy(db: Session, company_id: int, chain: List[int], component_id: int) -> Optional[PartChangeEntry]:
    return (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.carried_from_entry_id.in_(chain), PartChangeEntry.component_part_id == component_id)
        .order_by(PartChangeEntry.id)
        .first()
    )


def _active_bom_lines(db: Session, company_id: int, unit: Part, target: Part) -> Optional[List[BOMItem]]:
    """The lines of ``unit``'s ACTIVE BOM naming ``target`` (at most two read), or None when it has no active BOM.

    Owner Q3: only the revision the unit builds today counts -- never an older or draft revision that
    happens to list the part (``assemblies_using_component`` would accept those).
    """
    bom = active_bom(db, unit, company_id)
    if bom is None:
        return None
    return (
        tenant_query(db, BOMItem, company_id)
        .filter(BOMItem.bom_id == bom.id, BOMItem.component_part_id == target.id)
        .order_by(BOMItem.id)
        .limit(2)
        .all()
    )


def _plan_target(db: Session, company_id: int, unit: Part, target: Part, source: PartChangeEntry) -> _Plan:
    """Refuse (409 / 422) a unit that does not build ``target`` today, or plan its copy's line."""
    if unit.id == source.part_id:
        raise HTTPException(
            status_code=422, detail=UNIT_IS_SOURCE_DETAIL.format(unit=unit.part_number, part=target.part_number)
        )
    lines = _active_bom_lines(db, company_id, unit, target)
    if lines is None:
        raise HTTPException(
            status_code=409, detail=NO_ACTIVE_BOM_DETAIL.format(unit=unit.part_number, part=target.part_number)
        )
    if not lines:
        raise HTTPException(
            status_code=409, detail=NOT_ON_ACTIVE_BOM_DETAIL.format(unit=unit.part_number, part=target.part_number)
        )
    revision = (unit.revision or "").strip()
    if not revision:
        raise HTTPException(status_code=409, detail=UNIT_REVISION_DETAIL.format(unit=unit.part_number))
    if len(lines) == 1:
        return _Plan(target, unit, revision, lines[0].id, change_log._clean(lines[0].find_number), False)
    # Several lines name the part: the find number is never guessed.
    return _Plan(target, unit, revision, None, None, True)


def _carried_links(
    db: Session, company_id: int, user: Any, source: PartChangeEntry, unit: Part, target: Part
) -> Tuple[Optional[int], Optional[int], List[str]]:
    """The ECO and drawing a copy may still cite (owner Q3), and the names of the ones dropped."""
    dropped: List[str] = []
    eco_id = source.eco_id
    if eco_id is not None:
        found = (
            tenant_query(db, EngineeringChangeOrder, company_id)
            .filter(EngineeringChangeOrder.id == eco_id)
            .with_entities(EngineeringChangeOrder.id)
            .scalar()
        )
        if found is None:
            eco_id = None
            dropped.append("eco_id")
    document_id = source.document_id
    if document_id is not None:
        owner = (
            tenant_query(db, Document, company_id)
            .filter(Document.id == document_id)
            .with_entities(Document.part_id)
            .first()
        )
        visible = visible_document_ids(db, company_id, user, [document_id])
        if owner is None or document_id not in visible or owner[0] not in (None, unit.id, target.id):
            # A drawing of the source's own unit (or one the carrier cannot open) is not this unit's.
            document_id = None
            dropped.append("document_id")
    return eco_id, document_id, dropped


def _verifiable_now(db: Session, company_id: int, copies: List[PartChangeEntry]) -> Dict[int, bool]:
    """Advisory (owner Q9): whether a live, released, unfinished work order for each copy's unit or part
    exists -- the evidence ``verify`` would accept for a copy (it has no nest). One tenant-scoped read."""
    part_ids = {c.part_id for c in copies} | {c.component_part_id for c in copies if c.component_part_id}
    if not part_ids:
        return {}
    open_parts = {
        row.part_id
        for row in tenant_query(db, WorkOrder, company_id)
        .filter(
            WorkOrder.part_id.in_(sorted(part_ids)),
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.actual_end.is_(None),
        )
        .all()
        if change_log.unbuilt_work_order_detail(row) is None
    }
    return {c.id: bool({c.part_id, c.component_part_id} & open_parts) for c in copies}


def carry_to_same_as(
    db: Session,
    entry_id: int,
    payload: PartChangeCarryRequest,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> CarryResult:
    """Carry entry ``entry_id`` to the same-as parts in ``payload.targets``. Writes copies; never commits."""
    # 1. Gates, before anything is read.
    change_log.assert_person_writer(user)
    change_log.assert_not_badge_only(user)
    change_log._require_engineering(user)
    # 2. The body.
    reason = change_log._required_text(payload.reason, "reason")
    components = [target.component_part_id for target in payload.targets]
    if len(set(components)) != len(components):
        raise HTTPException(status_code=422, detail=DUPLICATE_TARGET_DETAIL)
    # 3. The source's parts, unlocked (only to know which rows to lock).
    head = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.id == entry_id)
        .with_entities(PartChangeEntry.part_id, PartChangeEntry.component_part_id)
        .first()
    )
    if head is None:
        raise HTTPException(status_code=404, detail=change_log.ENTRY_NOT_FOUND)
    # 4. Locks: every part in ascending id, then the entry.
    wanted = {head.part_id} | set(components) | {target.unit_part_id for target in payload.targets}
    if head.component_part_id is not None:
        wanted.add(head.component_part_id)
    parts = _lock_parts(db, company_id, wanted)
    source = change_log._lock_entry_or_404(db, company_id, entry_id)
    if source.part_id != head.part_id or source.component_part_id != head.component_part_id:
        # Edited between the unlocked read and the lock: the locked part set no longer covers it.
        raise HTTPException(status_code=409, detail=change_log.STALE_DETAIL)

    # 5a. Source probes.
    change_log._expect_version(source, payload.expected_version)
    label = entry_label(source.id)
    change_log._require_kind(source, KIND_ENGINEERING_CHANGE, "carried to the same-as parts")
    if source.scope != SCOPE_ALL_UNITS:
        raise HTTPException(status_code=409, detail=THIS_UNIT_ONLY_DETAIL.format(label=label, unit=source.unit_number))
    change_log._require_status(source, CARRYABLE_STATUSES, "carried")
    if source.carried_from_entry_id is not None:
        raise HTTPException(
            status_code=409,
            detail=COPY_SOURCE_DETAIL.format(label=label, source=entry_label(source.carried_from_entry_id)),
        )
    member_id: Optional[int] = None
    members: List[int] = []
    for candidate in (source.component_part_id, source.part_id):
        if candidate is None:
            continue
        group = member_part_ids(db, company_id, candidate)
        if len(group) > 1:
            member_id, members = candidate, group
            break
    if member_id is None:
        raise HTTPException(status_code=409, detail=NOT_GROUPED_DETAIL.format(label=label))
    member = parts[member_id]

    # 5b. Target probes, in request order. Refusals raise; skips and existing copies are outcomes.
    chain = _reconfirm_chain(db, company_id, source)
    outcomes: List[Optional[CarryOutcome]] = []
    plans: List[Optional[_Plan]] = []
    for request in payload.targets:
        target, unit = parts[request.component_part_id], parts[request.unit_part_id]
        if target.id == member.id:
            raise HTTPException(status_code=422, detail=TARGET_IS_SOURCE_DETAIL.format(part=target.part_number))
        if target.id not in members:
            raise HTTPException(
                status_code=409, detail=NOT_A_MEMBER_DETAIL.format(part=target.part_number, member=member.part_number)
            )
        # Skips first: the BOM and where-used reads leave deleted parents out, so checked the other way
        # round a deleted unit would answer 409 instead of being skipped.
        skipped = _skip(target) or _skip(unit)
        if skipped is not None:
            outcomes.append(CarryOutcome(target.id, unit.id, skipped))
            plans.append(None)
            continue
        plan = _plan_target(db, company_id, unit, target, source)
        existing = _existing_copy(db, company_id, chain, target.id)
        if existing is not None:
            outcomes.append(
                CarryOutcome(
                    target.id, unit.id, OUTCOME_ALREADY_CARRIED, entry=existing, existing_unit_part_id=existing.part_id
                )
            )
            plans.append(None)
            continue
        outcomes.append(None)
        plans.append(plan)

    # 6. The copies.
    now = datetime.utcnow()
    today = company_today(db, company_id)
    not_carried = [field for field in NOT_CARRIED_FIELDS if getattr(source, field) is not None]
    written: List[Tuple[int, PartChangeEntry, PartChangeEvent, _Plan, List[str]]] = []
    for index, plan in enumerate(plans):
        if plan is None:
            continue
        eco_id, document_id, dropped = _carried_links(db, company_id, user, source, plan.unit, plan.target)
        copy = PartChangeEntry(
            company_id=company_id,
            part_id=plan.unit.id,
            part_revision=plan.revision,
            kind=KIND_ENGINEERING_CHANGE,
            status=STATUS_RECORDED,
            title=source.title,
            description=source.description,
            find_number=plan.find_number,
            component_part_id=plan.target.id,
            component_revision=change_log._clean(plan.target.revision),
            component_part_revision_id=None,
            bom_item_id=plan.bom_item_id,
            document_id=document_id,
            eco_id=eco_id,
            scope=SCOPE_ALL_UNITS,
            author_id=user.id,
            author_name=user.full_name,
            occurred_on=today,
            source=SOURCE_APP,
            carried_from_entry_id=source.id,
            created_by=user.id,
            created_at=now,
            updated_by=user.id,
            updated_at=now,
        )
        db.add(copy)
        db.flush()
        event = change_log._record_event(
            db,
            copy,
            user,
            kind=EVENT_RECORDED,
            to_status=STATUS_RECORDED,
            body=f"Carried from {label}: {reason}",
            changes={
                **change_log._snapshot(copy),
                "carried_from_entry_id": source.id,
                **({"dropped_links": dropped} if dropped else {}),
                **({"not_carried": not_carried} if not_carried else {}),
                **({"ambiguous_bom_line": True} if plan.ambiguous else {}),
            },
            now=now,
        )
        notifications.emit_change_event(
            db,
            event_type=notifications.RECORDED_EVENT_TYPE,
            entry=copy,
            event=event,
            actor=user,
            work_order_id=None,
            status=STATUS_RECORDED,
        )
        written.append((index, copy, event, plan, dropped))

    verifiable = _verifiable_now(db, company_id, [copy for _, copy, _, _, _ in written])
    for index, copy, _, plan, dropped in written:
        outcomes[index] = CarryOutcome(
            plan.target.id,
            plan.unit.id,
            OUTCOME_CREATED,
            entry=copy,
            dropped_links=tuple(dropped),
            ambiguous_bom_line=plan.ambiguous,
            verifiable_now=verifiable.get(copy.id, False),
        )

    # 7. Required audit rows, last.
    for _, copy, event, plan, dropped in written:
        change_log.log_entry_carried(
            audit,
            copy,
            event,
            unit_part_number=plan.unit.part_number,
            source=source,
            reason=reason,
            dropped_links=dropped,
        )

    numbers = {part.id: part.part_number for part in parts.values()}
    final = [outcome for outcome in outcomes if outcome is not None]
    missing = {
        o.existing_unit_part_id for o in final if o.existing_unit_part_id and o.existing_unit_part_id not in numbers
    }
    if missing:
        numbers.update(
            {
                row.id: row.part_number
                for row in tenant_query(db, Part, company_id)
                .filter(Part.id.in_(sorted(missing)))
                .with_entities(Part.id, Part.part_number)
                .all()
            }
        )
    return CarryResult(source, final, numbers)
