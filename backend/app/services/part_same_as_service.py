"""Same-as groups (unit change log PR 10a, migration 145): THE one writer of ``part_same_as_groups`` /
``part_same_as_members``, and the one resolver every combined read calls.

What a group means (owner decision Q1, 2026-12-11): the parts in it are the IDENTICAL physical item
-- same drawing geometry, cut from the same DXF -- asserted by a PERSON with a required reason. The
ERP cannot test that (find numbers shift between units, part numbers differ by construction, and no
part carries a geometry hash), so nothing here proposes, scores or auto-links: the candidates read
returns HINTS a person reads, ordered by part number, never by how many hints match.

A group is symmetric (Q2): linking A~B and B~C puts A, B and C in one group. Display only (Q8, Q11):
the part pages read :func:`member_part_ids` to show change-log entries and laser-nest history
together. Verification, carry-forward, the floor "changed -- verify" chip, the per-part export, part
history, the laser nest parts matcher, MRP, inventory, costing, BOM alternates and renumber never
read a group.

Writes (link / unlink)
----------------------
* Gate, in this order, before anything is read: :func:`assert_same_as_person` (any API token 403
  ``credentials.API_TOKEN_PART_SAME_AS``; any non-person credential 403), then
  ``part_change_service.assert_not_badge_only`` (a badge-only kiosk session 403), then
  ``part_change_service._require_engineering`` (Admin / Manager or the per-user Engineering grant).
* A required reason (422 when blank).
* Part rows are row-locked in ascending id order, then the group row(s); every refusal is raised
  before the first mutation. A concurrent link that slips past the locks (SQLite ignores ``FOR
  UPDATE``) hits ``uq_part_same_as_members_company_part`` or the group's ``version_id_col``; the
  router maps ``IntegrityError`` / ``StaleDataError`` to 409 after a rollback.
* REQUIRED audit (``AuditService.log_required``), written after the last flush (the audit-chain lock
  is global and taken last): a ``part_same_as_group`` CREATE / DELETE row when a group is created or
  dissolved, and one ``part_same_as_member`` CREATE / DELETE row per member added or removed. The
  member rows are a RESOLVER INDEX, physically deleted on unlink (Q3); the audit rows are the record.
  The router wraps the verb in ``app.api.audit_guard.required_audit`` (503, nothing saved).

Membership rules (link; Q6, Q12)
--------------------------------
Both parts live (``is_deleted``) and in the active company (404), different parts (422), both active
(409), both ``part_type == manufactured`` (409: shared hardware, consumables and purchased parts are
already one part; assemblies and unit parts are ASSEMBLY), not two different customers when both
carry one (409), not used on a common live parent assembly (409: "different units" as the ERP can
test it, :func:`app.services.part_change_service.assemblies_using_component`). Then: neither grouped
-> a new group with both; one grouped -> the other joins it (CAS on ``expected_group_version``, which
is REQUIRED then: 422 when left out); both in the same group -> 409; two different groups -> 409
naming both (merge is out of 10a, Q4).

The customer and common-parent rules hold GROUP-WIDE, not just for the requested pair: a group is
symmetric, so a part joining a group must pass both rules against EVERY current member (deleted and
inactive members included -- they still define the group), or A (customer X) ~ B (no customer)
followed by C (customer Y) ~ B would mix two customers, and C ~ B with C on A's unit would make two
items of one unit "the same". :func:`_cross_refusal` is that one probe, shared by the link verb and
the candidates read so the dialog and the 409 cannot disagree.

A member that is later deactivated or soft-deleted stays in its group (Q12) and can still be
unlinked: unlink resolves the part through the tombstone, so the hard-delete refusal ("unlink it
first") is never a dead end.

Nothing here commits.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_SAME_AS, is_api_token_credential, is_interactive_person
from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem
from app.models.part import Part, PartType, normalize_part_type_value
from app.models.part_same_as import PartSameAsGroup, PartSameAsMember
from app.schemas.part_same_as import (
    CANDIDATE_DEFAULT_LIMIT,
    CANDIDATE_MAX_LIMIT,
    PartSameAsCandidate,
    PartSameAsCandidateList,
    PartSameAsGroupResponse,
    PartSameAsMemberResponse,
    PartSameAsRead,
    PartSameAsUnit,
)
from app.services.audit_service import AuditService
from app.services.part_change_service import (
    INSUFFICIENT,
    PART_NOT_FOUND,
    _require_engineering,
    _user_names,
    assert_not_badge_only,
    normalized_find_number,
    part_for_read_or_404,
)

GROUP_RESOURCE = "part_same_as_group"
MEMBER_RESOURCE = "part_same_as_member"

REQUIRED_AUDIT_DETAIL = "The audit record for this same-as change could not be saved; nothing was changed. Retry."
STALE_DETAIL = "This part's same-as group changed since you loaded it. Refresh and retry."
CONFLICT_DETAIL = (
    "This part's same-as group was changed by another request at the same time. Nothing was saved; refresh "
    "and retry."
)
SAME_PART_DETAIL = "A part cannot be linked to itself."
GROUP_VERSION_REQUIRED_DETAIL = (
    "expected_group_version is required when either part is already in a same-as group: send the group's version "
    "as you last read it."
)
REASON_REQUIRED_DETAIL = "reason is required"


# --------------------------------------------------------------------------- gates


def assert_same_as_person(user: Any) -> None:
    """Refuse an API token (its own text) and any non-person credential, before anything is read."""
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_PART_SAME_AS)
    if not is_interactive_person(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)


def _gate(user: Any) -> None:
    assert_same_as_person(user)
    assert_not_badge_only(user)
    _require_engineering(user)


def _reason(text: Optional[str]) -> str:
    value = (text or "").strip()
    if not value:
        raise HTTPException(status_code=422, detail=REASON_REQUIRED_DETAIL)
    return value


# --------------------------------------------------------------------------- reads shared by both halves


def _lock_part(db: Session, company_id: int, part_id: int, *, live: bool) -> Part:
    query = tenant_query(db, Part, company_id).filter(Part.id == part_id)
    if live:
        query = query.filter(Part.is_deleted == False)  # noqa: E712
    part = query.with_for_update().populate_existing().first()
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND)
    return part


def _membership(db: Session, company_id: int, part_id: int) -> Optional[PartSameAsMember]:
    return (
        tenant_query(db, PartSameAsMember, company_id)
        .filter(PartSameAsMember.part_id == part_id)
        .populate_existing()
        .first()
    )


def _lock_group(db: Session, company_id: int, group_id: int) -> PartSameAsGroup:
    group = (
        tenant_query(db, PartSameAsGroup, company_id)
        .filter(PartSameAsGroup.id == group_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if group is None:
        # Reachable: a concurrent unlink that dissolved this group deleted it (and the member row this
        # request read before it waited on the lock) without locking this request's part.
        raise HTTPException(status_code=409, detail=CONFLICT_DETAIL)
    return group


def member_part_ids(db: Session, company_id: int, part_id: int) -> List[int]:
    """``[part_id]`` when the part is in no group, else every member's id (ascending).

    Soft-deleted and inactive members are INCLUDED: a deleted member is a historical record
    (invariant 3's records-vs-selection line), and this feeds display reads only.
    """
    member = _membership(db, company_id, part_id)
    if member is None:
        return [part_id]
    rows = (
        tenant_query(db, PartSameAsMember, company_id)
        .filter(PartSameAsMember.group_id == member.group_id)
        .with_entities(PartSameAsMember.part_id)
        .order_by(PartSameAsMember.part_id)
        .all()
    )
    return [row.part_id for row in rows]


def parents_by_component(
    db: Session, company_id: int, component_ids: Iterable[int]
) -> Dict[int, List[Tuple[int, str]]]:
    """``component id -> [(parent id, parent part number), ...]``: live assemblies whose live BOM lists it.

    The batched twin of ``part_change_service.assemblies_using_component`` (same predicates, every
    table tenant-scoped on its own), ordered by parent part number.
    """
    wanted = sorted({value for value in component_ids if value is not None})
    if not wanted:
        return {}
    rows = (
        db.query(BOMItem.component_part_id, Part.id, Part.part_number)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .join(Part, Part.id == BOM.part_id)
        .filter(
            BOMItem.component_part_id.in_(wanted),
            BOMItem.company_id == company_id,
            BOM.company_id == company_id,
            BOM.is_deleted == False,  # noqa: E712
            Part.company_id == company_id,
            Part.is_deleted == False,  # noqa: E712
        )
        .distinct()
        .all()
    )
    result: Dict[int, Dict[int, str]] = {}
    for component_id, parent_id, parent_number in rows:
        if parent_id == component_id:
            continue
        result.setdefault(component_id, {})[parent_id] = parent_number
    return {
        component_id: sorted(parents.items(), key=lambda item: (item[1], item[0]))
        for component_id, parents in result.items()
    }


def group_member_parts(db: Session, company_id: int, group_ids: Iterable[int]) -> Dict[int, List[Part]]:
    """``group id -> [member Part, ...]`` (ascending part id), read THROUGH the tombstone.

    Deleted and inactive members are included: they still define the group (Q12), so the group-wide
    customer and common-parent rules are judged against them too.
    """
    wanted = sorted(set(group_ids))
    if not wanted:
        return {}
    rows = (
        tenant_query(db, PartSameAsMember, company_id)
        .filter(PartSameAsMember.group_id.in_(wanted))
        .order_by(PartSameAsMember.part_id)
        .all()
    )
    parts = {
        row.id: row
        for row in tenant_query(db, Part, company_id).filter(Part.id.in_([m.part_id for m in rows] or [-1])).all()
    }
    result: Dict[int, List[Part]] = {gid: [] for gid in wanted}
    for member in rows:
        part = parts.get(member.part_id)
        if part is not None:
            result[member.group_id].append(part)
    return result


# --------------------------------------------------------------------------- the shared probe list


def part_not_linkable(part: Part) -> Optional[Tuple[int, str]]:
    """Why ``part`` itself cannot join a group, as ``(status, detail)``, or None.

    Shared by the link verb (the error it raises) and the candidates read (its ``blocked_reason``
    and its filter), so the dialog and the 409 cannot disagree.
    """
    if part.is_deleted:
        return 404, PART_NOT_FOUND
    if not part.is_active:
        return 409, f"Part {part.part_number} is inactive. Activate it before linking it as the same item."
    part_type = normalize_part_type_value(part.part_type)
    if part_type != PartType.MANUFACTURED.value:
        return 409, (
            f"Part {part.part_number} is a {part_type.replace('_', ' ')} part. Only manufactured parts can be linked "
            "as the same physical item (shared hardware, purchased parts and assemblies are one part already)."
        )
    return None


def _customers_differ(part: Part, other: Part) -> bool:
    return part.customer_id is not None and other.customer_id is not None and part.customer_id != other.customer_id


def _cross_refusal(
    left: Sequence[Part],
    right: Sequence[Part],
    parents: Dict[int, List[Tuple[int, str]]],
    *,
    requested: Tuple[int, int],
) -> Optional[Tuple[int, str]]:
    """Why the parts of ``left`` and ``right`` cannot all be one group, as ``(status, detail)``, or None.

    ``left`` / ``right`` are the two sides a link would merge: a lone part, or every member of the
    group it is in. Every (left, right) pair must pass the customer rule and the common-parent rule.
    A refusal on a pair other than the ``requested`` one says which member it is.
    """
    for one in left:
        for two in right:
            if one.id == two.id:
                continue
            via = ""
            if {one.id, two.id} != set(requested):
                via = " (one of them is already in the same-as group this link would join)"
            if _customers_differ(one, two):
                return 409, (
                    f"Parts {one.part_number} and {two.part_number} belong to different customers, so they cannot "
                    f"be the same item{via}."
                )
            mine = dict(parents.get(one.id, []))
            shared = sorted(number for parent_id, number in parents.get(two.id, []) if parent_id in mine)
            if shared:
                return 409, (
                    f"Parts {one.part_number} and {two.part_number} are both used on {', '.join(shared)}{via}. "
                    "Same-as links the same item on DIFFERENT units; two items of one assembly are not the same part."
                )
    return None


def _pair_refusal(part: Part, other: Part, parents: Dict[int, List[Tuple[int, str]]]) -> Optional[Tuple[int, str]]:
    """Why ``part`` and ``other`` cannot be the same item, as ``(status, detail)``, or None."""
    for candidate in (part, other):
        refusal = part_not_linkable(candidate)
        if refusal is not None:
            return refusal
    return _cross_refusal([part], [other], parents, requested=(part.id, other.id))


# --------------------------------------------------------------------------- audit


def _member_snapshot(member: PartSameAsMember, part: Part) -> Dict[str, Any]:
    return {
        "group_id": member.group_id,
        "part_id": part.id,
        "part_number": part.part_number,
        "part_revision": part.revision,
        "reason": member.reason,
    }


def _log_member(
    audit: AuditService,
    action: str,
    member: PartSameAsMember,
    part: Part,
    *,
    company_id: int,
    reason: str,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    snapshot = _member_snapshot(member, part)
    verb = "Linked" if action == "CREATE" else "Unlinked"
    audit.log_required(
        AuditService.ACTIONS[action],
        MEMBER_RESOURCE,
        resource_id=member.id,
        resource_identifier=part.part_number,
        description=f"{verb} part {part.part_number} {'to' if action == 'CREATE' else 'from'} same-as group "
        f"#{member.group_id}",
        new_values=snapshot if action == "CREATE" else None,
        old_values=snapshot if action == "DELETE" else None,
        extra_data={
            "event": "part_same_as_linked" if action == "CREATE" else "part_same_as_unlinked",
            "group_id": member.group_id,
            "part_id": part.id,
            "part_number": part.part_number,
            "reason": reason,
            **(extra or {}),
        },
        company_id=company_id,
    )


def _log_group(
    audit: AuditService,
    action: str,
    group_id: int,
    part_numbers: Sequence[str],
    *,
    company_id: int,
    reason: str,
    version: Optional[int],
) -> None:
    label = f"same-as group #{group_id}"
    values = {"group_id": group_id, "part_numbers": list(part_numbers), "version": version}
    audit.log_required(
        AuditService.ACTIONS[action],
        GROUP_RESOURCE,
        resource_id=group_id,
        resource_identifier=label,
        description=(
            f"Created {label}: {', '.join(part_numbers)}"
            if action == "CREATE"
            else f"Dissolved {label} (one member left): {', '.join(part_numbers)}"
        ),
        new_values=values if action == "CREATE" else None,
        old_values=values if action == "DELETE" else None,
        extra_data={
            "event": "part_same_as_group_created" if action == "CREATE" else "part_same_as_group_dissolved",
            "reason": reason,
        },
        company_id=company_id,
    )


# --------------------------------------------------------------------------- writes


def link(
    db: Session,
    part_id: int,
    other_part_id: int,
    reason: Optional[str],
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
    expected_group_version: Optional[int] = None,
) -> int:
    """Link ``part_id`` and ``other_part_id`` as the same physical item. Returns the group id. No commit."""
    _gate(user)
    text = _reason(reason)
    if part_id == other_part_id:
        raise HTTPException(status_code=422, detail=SAME_PART_DETAIL)

    # Row locks in ascending id order, so two links over the same parts cannot deadlock.
    locked = {pid: _lock_part(db, company_id, pid, live=True) for pid in sorted((part_id, other_part_id))}
    part, other = locked[part_id], locked[other_part_id]
    refusal = _pair_refusal(part, other, parents_by_component(db, company_id, (part.id, other.id)))
    if refusal is not None:
        raise HTTPException(status_code=refusal[0], detail=refusal[1])

    mine, theirs = _membership(db, company_id, part.id), _membership(db, company_id, other.id)
    group_ids = sorted({m.group_id for m in (mine, theirs) if m is not None})
    groups = {gid: _lock_group(db, company_id, gid) for gid in group_ids}
    if mine is not None and theirs is not None:
        if mine.group_id == theirs.group_id:
            raise HTTPException(
                status_code=409,
                detail=f"Parts {part.part_number} and {other.part_number} are already in the same same-as group.",
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Parts {part.part_number} and {other.part_number} are already in different same-as groups "
                f"(#{mine.group_id} and #{theirs.group_id}). Unlink one of them first, then link it again."
            ),
        )
    if group_ids:
        # Joining an existing group: the person must have seen the group they are joining (CAS).
        if expected_group_version is None:
            raise HTTPException(status_code=422, detail=GROUP_VERSION_REQUIRED_DETAIL)
        if groups[group_ids[0]].version != expected_group_version:
            raise HTTPException(status_code=409, detail=STALE_DETAIL)
        # The group-wide rules: the joining part against EVERY current member, before any mutation.
        joining = other if mine is not None else part
        members_of = group_member_parts(db, company_id, group_ids)[group_ids[0]]
        group_refusal = _cross_refusal(
            [joining],
            members_of,
            parents_by_component(db, company_id, [joining.id] + [m.id for m in members_of]),
            requested=(part.id, other.id),
        )
        if group_refusal is not None:
            raise HTTPException(status_code=group_refusal[0], detail=group_refusal[1])
    elif expected_group_version is not None:
        # Neither part is grouped (any more): the version the caller saw names a group that is gone.
        raise HTTPException(status_code=409, detail=STALE_DETAIL)

    now = datetime.utcnow()
    if not group_ids:
        group = PartSameAsGroup(company_id=company_id, created_by=user.id, created_at=now, updated_at=now)
        db.add(group)
        db.flush()
        added = [part, other]
    else:
        group = groups[group_ids[0]]
        group.updated_at = now  # an ORM update of the group row: bumps ``version`` (version_id_col)
        added = [other if mine is not None else part]
    members: List[Tuple[PartSameAsMember, Part]] = []
    for member_part in added:
        member = PartSameAsMember(
            company_id=company_id,
            group_id=group.id,
            part_id=member_part.id,
            added_by=user.id,
            added_at=now,
            reason=text,
        )
        db.add(member)
        members.append((member, member_part))
    db.flush()

    # Required audit LAST, after every flush.
    if not group_ids:
        _log_group(
            audit,
            "CREATE",
            group.id,
            [p.part_number for p in added],
            company_id=company_id,
            reason=text,
            version=group.version,
        )
    for member, member_part in members:
        _log_member(
            audit,
            "CREATE",
            member,
            member_part,
            company_id=company_id,
            reason=text,
            extra={"linked_with_part_id": (other if member_part is part else part).id, "group_version": group.version},
        )
    return group.id


def unlink(
    db: Session,
    part_id: int,
    reason: Optional[str],
    expected_version: int,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> Optional[int]:
    """Remove ``part_id`` from its group. Returns the group id, or None when the group was dissolved.

    The part is resolved THROUGH the tombstone (a soft-deleted member stays unlinkable). A group left
    with one member is dissolved: that member row and the group are deleted too, one audit row each.
    """
    _gate(user)
    text = _reason(reason)
    part = _lock_part(db, company_id, part_id, live=False)
    member = _membership(db, company_id, part.id)
    if member is None:
        raise HTTPException(status_code=409, detail=f"Part {part.part_number} is not in a same-as group.")
    group = _lock_group(db, company_id, member.group_id)
    if group.version != expected_version:
        raise HTTPException(status_code=409, detail=STALE_DETAIL)
    group_id = group.id
    remaining = (
        tenant_query(db, PartSameAsMember, company_id)
        .filter(PartSameAsMember.group_id == group_id, PartSameAsMember.id != member.id)
        .order_by(PartSameAsMember.id)
        .all()
    )
    remaining_parts = {
        row.id: row
        for row in tenant_query(db, Part, company_id).filter(Part.id.in_([m.part_id for m in remaining] or [-1])).all()
    }

    removed: List[Tuple[Dict[str, Any], Part, int, bool]] = [(_member_snapshot(member, part), part, member.id, False)]
    db.delete(member)
    dissolved = len(remaining) <= 1
    if dissolved:
        for last in remaining:
            last_part = remaining_parts[last.part_id]
            removed.append((_member_snapshot(last, last_part), last_part, last.id, True))
            db.delete(last)
        db.flush()
        all_numbers = [snapshot["part_number"] for snapshot, *_ in removed]
        version = group.version
        db.delete(group)
    else:
        group.updated_at = datetime.utcnow()  # bumps ``version``
    db.flush()

    # Required audit LAST, after every flush.
    for snapshot, member_part, member_id, by_dissolve in removed:
        audit.log_required(
            AuditService.ACTIONS["DELETE"],
            MEMBER_RESOURCE,
            resource_id=member_id,
            resource_identifier=member_part.part_number,
            description=f"Unlinked part {member_part.part_number} from same-as group #{group_id}"
            + (" (group dissolved)" if by_dissolve else ""),
            old_values=snapshot,
            extra_data={
                "event": "part_same_as_unlinked",
                "group_id": group_id,
                "part_id": member_part.id,
                "part_number": member_part.part_number,
                "reason": text,
                "unlinked_part_id": part.id,
                "group_dissolved": dissolved,
            },
            company_id=company_id,
        )
    if dissolved:
        _log_group(audit, "DELETE", group_id, all_numbers, company_id=company_id, reason=text, version=version)
        return None
    return group_id


# --------------------------------------------------------------------------- reads (pure)


def _units(parents: Dict[int, List[Tuple[int, str]]], part_id: int) -> List[PartSameAsUnit]:
    return [PartSameAsUnit(part_id=pid, part_number=number) for pid, number in parents.get(part_id, [])]


def group_for_part(db: Session, company_id: int, part_id: int) -> PartSameAsRead:
    """The part's group with every member (deleted and inactive members flagged), or ``group: null``.

    Resolves the asked part through the tombstone (the change-log read rule). Pure read.
    """
    part = part_for_read_or_404(db, company_id, part_id)
    member = _membership(db, company_id, part.id)
    if member is None:
        return PartSameAsRead(part_id=part.id, group=None)
    group = tenant_query(db, PartSameAsGroup, company_id).filter(PartSameAsGroup.id == member.group_id).one()
    rows = (
        tenant_query(db, PartSameAsMember, company_id)
        .filter(PartSameAsMember.group_id == group.id)
        .order_by(PartSameAsMember.id)
        .all()
    )
    parts = {
        row.id: row for row in tenant_query(db, Part, company_id).filter(Part.id.in_([m.part_id for m in rows])).all()
    }
    parents = parents_by_component(db, company_id, parts.keys())
    names = _user_names(db, company_id, [group.created_by] + [m.added_by for m in rows])
    ordered = sorted(rows, key=lambda m: (parts[m.part_id].part_number, m.part_id))
    return PartSameAsRead(
        part_id=part.id,
        group=PartSameAsGroupResponse(
            id=group.id,
            label=group.label,
            note=group.note,
            version=group.version,
            created_by=group.created_by,
            created_by_name=names.get(group.created_by),
            created_at=group.created_at,
            updated_at=group.updated_at,
            members=[
                PartSameAsMemberResponse(
                    member_id=m.id,
                    part_id=m.part_id,
                    part_number=parts[m.part_id].part_number,
                    revision=parts[m.part_id].revision,
                    name=parts[m.part_id].name,
                    part_type=normalize_part_type_value(parts[m.part_id].part_type),
                    customer_id=parts[m.part_id].customer_id,
                    customer_name=parts[m.part_id].customer_name,
                    is_active=bool(parts[m.part_id].is_active),
                    is_deleted=bool(parts[m.part_id].is_deleted),
                    units=_units(parents, m.part_id),
                    reason=m.reason,
                    added_by=m.added_by,
                    added_by_name=names.get(m.added_by),
                    added_at=m.added_at,
                )
                for m in ordered
            ],
        ),
    )


def _norm(text: Optional[str]) -> Optional[str]:
    value = (text or "").strip().lower()
    return value or None


def _line_keys(db: Session, company_id: int, component_ids: Iterable[int]) -> Dict[int, Tuple[Set[str], Set[str]]]:
    """``component id -> (find numbers, splice groups)`` over its lines on live BOMs of live parents."""
    wanted = sorted(set(component_ids))
    if not wanted:
        return {}
    rows = (
        db.query(BOMItem.component_part_id, BOMItem.find_number, BOMItem.splice_group)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .join(Part, Part.id == BOM.part_id)
        .filter(
            BOMItem.component_part_id.in_(wanted),
            BOMItem.company_id == company_id,
            BOM.company_id == company_id,
            BOM.is_deleted == False,  # noqa: E712
            Part.company_id == company_id,
            Part.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    keys: Dict[int, Tuple[Set[str], Set[str]]] = {cid: (set(), set()) for cid in wanted}
    for component_id, find_number, splice_group in rows:
        finds, splices = keys[component_id]
        normalized = normalized_find_number(find_number)
        if normalized:
            finds.add(normalized)
        splice = (splice_group or "").strip().upper()
        if splice:
            splices.add(splice)
    return keys


def candidates(
    db: Session, company_id: int, part_id: int, *, limit: int = CANDIDATE_DEFAULT_LIMIT
) -> PartSameAsCandidateList:
    """Parts a person MAY link to ``part_id``, each with the hints that match. Pure read: writes nothing.

    Selection, so only live, active, manufactured parts of the company that the link verb would
    accept (the same probe list): not this part, not already in its group, not in another group when
    this part is grouped (that link is refused), and neither the customer rule nor the common-parent
    rule broken across the two sides the link would merge (this part's group, or the candidate's). A candidate needs at least one hint other than "same customer". Ordered by part number
    -- never by how many hints match -- and cut at ``limit`` with ``total`` / ``truncated``.
    """
    limit = max(1, min(int(limit), CANDIDATE_MAX_LIMIT))
    part = part_for_read_or_404(db, company_id, part_id)
    blocked = part_not_linkable(part)
    if blocked is not None:
        detail = "This part is deleted." if blocked[0] == 404 else blocked[1]
        return PartSameAsCandidateList(
            part_id=part.id, items=[], total=0, truncated=False, limit=limit, blocked_reason=detail
        )

    my_finds, my_splices = _line_keys(db, company_id, [part.id])[part.id]
    my_name = _norm(part.name)
    my_cpn = _norm(part.customer_part_number)

    # Prefilter in SQL on the non-customer hints; the exact comparisons run below in Python.
    hint_clauses = []
    if my_name:
        hint_clauses.append(func.lower(func.trim(Part.name)) == my_name)
    if my_cpn:
        hint_clauses.append(func.lower(func.trim(Part.customer_part_number)) == my_cpn)
    if my_finds or my_splices:
        line_query = (
            db.query(BOMItem.component_part_id)
            .join(BOM, BOM.id == BOMItem.bom_id)
            .filter(
                BOMItem.company_id == company_id, BOM.company_id == company_id, BOM.is_deleted == False
            )  # noqa: E712
        )
        line_clauses = []
        if my_finds:
            line_clauses.append(func.upper(func.trim(BOMItem.find_number)).in_(sorted(my_finds)))
        if my_splices:
            line_clauses.append(func.upper(func.trim(BOMItem.splice_group)).in_(sorted(my_splices)))
        hint_clauses.append(Part.id.in_(line_query.filter(or_(*line_clauses))))
    if not hint_clauses:
        return PartSameAsCandidateList(part_id=part.id, items=[], total=0, truncated=False, limit=limit)

    pool = (
        tenant_query(db, Part, company_id)
        .filter(
            Part.id != part.id,
            Part.is_deleted == False,  # noqa: E712
            Part.is_active == True,  # noqa: E712
            Part.part_type == PartType.MANUFACTURED,
            or_(*hint_clauses),
        )
        .order_by(Part.part_number, Part.id)
        .all()
    )
    pool = [other for other in pool if not _customers_differ(part, other)]
    pool_ids = [other.id for other in pool]

    memberships = {
        row.part_id: row.group_id
        for row in tenant_query(db, PartSameAsMember, company_id)
        .filter(PartSameAsMember.part_id.in_([part.id] + pool_ids))
        .all()
    }
    my_group = memberships.get(part.id)
    if my_group is not None:
        # Already in its group, or in another group (that link is refused 409): neither is a candidate.
        pool = [other for other in pool if other.id not in memberships]
    group_versions = {
        row.id: row.version
        for row in tenant_query(db, PartSameAsGroup, company_id)
        .filter(PartSameAsGroup.id.in_(sorted(set(memberships.values())) or [-1]))
        .all()
    }

    # The group-wide rules (the link verb's ``_cross_refusal``): this part's side is its whole group when
    # grouped; a grouped candidate's side is its whole group. Every pair across must pass.
    sides = group_member_parts(db, company_id, set(memberships.values()))
    my_side: List[Part] = sides.get(my_group, [part]) if my_group is not None else [part]
    their_sides = {
        other.id: (sides.get(memberships[other.id], [other]) if other.id in memberships else [other]) for other in pool
    }
    every_id = {p.id for p in my_side} | {p.id for side in their_sides.values() for p in side}
    parents = parents_by_component(db, company_id, every_id)
    pool = [
        other
        for other in pool
        if _cross_refusal(my_side, their_sides[other.id], parents, requested=(part.id, other.id)) is None
    ]
    keys = _line_keys(db, company_id, [other.id for other in pool])

    items: List[PartSameAsCandidate] = []
    for other in pool:
        signals: List[str] = []
        finds, splices = keys.get(other.id, (set(), set()))
        matching_finds = sorted(my_finds & finds)
        if part.customer_id is not None and other.customer_id == part.customer_id:
            signals.append("customer")
        if my_name and _norm(other.name) == my_name:
            signals.append("name")
        if matching_finds:
            signals.append("find_number")
        if my_splices & splices:
            signals.append("splice_group")
        if my_cpn and _norm(other.customer_part_number) == my_cpn:
            signals.append("customer_part_number")
        if not [signal for signal in signals if signal != "customer"]:
            continue
        group_id = memberships.get(other.id)
        items.append(
            PartSameAsCandidate(
                part_id=other.id,
                part_number=other.part_number,
                revision=other.revision,
                name=other.name,
                customer_id=other.customer_id,
                customer_name=other.customer_name,
                units=_units(parents, other.id),
                signals=signals,  # type: ignore[arg-type]
                matching_find_numbers=matching_finds,
                same_as_group_id=group_id,
                same_as_group_version=group_versions.get(group_id) if group_id is not None else None,
            )
        )
    total = len(items)
    return PartSameAsCandidateList(
        part_id=part.id, items=items[:limit], total=total, truncated=total > limit, limit=limit
    )


def same_as_hard_delete_refusal(db: Session, company_id: int, part_id: int, noun: str) -> Optional[str]:
    """Say why a same-as member cannot be physically deleted, or None.

    ``part_same_as_members.part_id`` is a plain FK with no ``ON DELETE``; a physical delete of a
    member would fail at flush on Postgres (a 500). Unlinking is the reasoned, audited way out.
    """
    member = _membership(db, company_id, part_id)
    if member is None:
        return None
    return (
        f"Cannot hard delete: this {noun.lower()} is in same-as group #{member.group_id}. Unlink it from its "
        "same-as group first."
    )
