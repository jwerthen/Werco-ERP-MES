"""Changing a part's revision: the one audited door, with an append-only history (migration 139).

``parts.revision`` is the part's CURRENT revision label. After a part is created, the ONLY code that
writes it is :func:`apply_part_revision_bump` -- reached through :func:`bump_part_revision` from
``POST /parts/{id}/revision`` (ADMIN / MANAGER), and directly from ``POST /parts/{id}/change-log``
when an engineering change recorded from a BOM line bumps that line's COMPONENT
(``part_change_service.record_bom_change``). The two generic edit doors that write the same ``parts`` rows --
``PUT /parts/{id}`` and ``PUT /materials/{id}`` -- refuse a CHANGED revision **409** through
:func:`assert_revision_unchanged`, before their first ``setattr``. An UNCHANGED revision passes:
the edit forms send ``revision`` on every save, and that must not start failing.

A bump:

* refuses a label that is not 1-5 letters or digits (422 -- the shared ``Revision`` pattern),
  a label equal to the current one (409), and a label the part has already been at (409);
* on the first bump of a part with no history, writes a SEED row for the revision it already
  carried (``previous_revision`` NULL, reason ``BASELINE_REASON``) before the bump row, so a
  history always starts from a known value. Forward-only: nothing is ever backfilled;
* writes the history row and the ``parts.revision`` change;
* writes a REQUIRED audit row (``AuditService.log_required``) in the same transaction. The router
  wraps the call in ``app.api.audit_guard.required_audit``, so a failed audit write rolls the whole
  bump back and answers 503.

Nothing here commits. The history rows are immutable (see ``app.models.part_revision``).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.engineering_change import EngineeringChangeOrder
from app.models.part import Part
from app.models.part_revision import BASELINE_REASON, PartRevision
from app.models.user import User
from app.schemas.part_revision import REASON_MAX_LENGTH, PartRevisionResponse
from app.services.audit_service import AuditService
from app.services.document_access import visible_document_or_404

# The shared ``Revision`` annotated type (``app.core.validation``): 1-5 letters or digits.
REVISION_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9]{1,5}$")

PART_NOT_FOUND_DETAIL = "Part not found"
USE_REVISION_DOOR_DETAIL = (
    "A part's revision is changed only through POST /parts/{id}/revision, which records a reason and the "
    "revision history. Use New revision on the part page."
)
REQUIRED_AUDIT_DETAIL = "The audit record for this revision change could not be saved; nothing was changed. Retry."


def normalize_revision_label(raw: Optional[str]) -> str:
    """``raw`` stripped and upper-cased, or **422** when it is not 1-5 letters or digits."""
    label = (raw or "").strip().upper()
    if not REVISION_LABEL_PATTERN.match(label):
        raise HTTPException(status_code=422, detail="new_revision must be 1-5 letters or digits (for example B or 02)")
    return label


def normalize_reason(raw: Optional[str]) -> str:
    """``raw`` stripped, or **422** naming the missing reason."""
    reason = (raw or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="reason is required: say why the part's revision changes (reason)")
    if len(reason) > REASON_MAX_LENGTH:
        raise HTTPException(status_code=422, detail=f"reason must be {REASON_MAX_LENGTH} characters or fewer")
    return reason


def same_revision_label(left: Optional[str], right: Optional[str]) -> bool:
    """Revision labels compared the way every revision door compares them: trimmed, case-folded."""
    return (left or "").strip().upper() == (right or "").strip().upper()


def assert_revision_unchanged(part: Part, update_data: Dict[str, Any]) -> None:
    """The ``PUT /parts/{id}`` and ``PUT /materials/{id}`` half of "one door for revisions".

    Call BEFORE the first ``setattr``. Mutates ``update_data``:

    * a ``revision`` equal to the stored one (case-insensitively) is DROPPED, so the generic
      ``setattr`` loop cannot rewrite even its case -- this function's callers are then provably
      not writers of ``parts.revision``;
    * an explicit ``null`` is dropped too (the column is never cleared by an edit form);
    * anything else is refused **409**, writing nothing.
    """
    if "revision" not in update_data:
        return
    sent = update_data["revision"]
    if sent is None or same_revision_label(sent, part.revision):
        update_data.pop("revision")
        return
    raise HTTPException(status_code=409, detail=USE_REVISION_DOOR_DETAIL)


def lock_live_part_or_404(db: Session, company_id: int, part_id: int) -> Part:
    """The active company's NON-deleted part ``part_id``, row-locked for the bump, else **404**.

    A tombstoned part is not revised (invariant 3: a deleted record is not selected into new
    work); restore it first. The lock serializes concurrent bumps of one part on Postgres, so the
    lazily written seed row and the ``previous_revision`` each bump records cannot race; SQLite
    ignores ``FOR UPDATE`` and the unique constraint is the backstop there.
    """
    part = (
        tenant_query(db, Part, company_id)
        .filter(Part.id == part_id, Part.is_deleted == False)  # noqa: E712
        .with_for_update()
        .populate_existing()
        .first()
    )
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND_DETAIL)
    return part


def hard_delete_history_refusal(db: Session, company_id: int, part_id: int, noun: str) -> Optional[str]:
    """Say why a part with revision history cannot be physically deleted, or return None.

    ``part_revisions.part_id`` is a plain FK with no ``ON DELETE`` and the rows are append-only, so a
    physical delete of a part with history would fail at flush on Postgres (a 500 that says nothing)
    and orphan the history on SQLite. Both hard-delete doors (``DELETE /parts/{id}`` and
    ``DELETE /materials/{id}``) ask this before writing anything. Scoped to the active company.

    The part change log (migration 142) is the same kind of record: ``part_change_entries.part_id``
    and ``component_part_id`` are plain FKs with no ``ON DELETE``, so a part an entry names -- as its
    part or as the changed component -- is refused here too. So is a part a laser nest parts-table
    row or its ledger names (migration 143; :func:`laser_nest_part_reference_counts`), and a part in a
    same-as group (migration 145) until it is unlinked.
    """
    from app.services.part_change_service import part_reference_count

    count = tenant_query(db, PartRevision, company_id).filter(PartRevision.part_id == part_id).count()
    if count:
        rows = "row" if count == 1 else "rows"
        return (
            f"Cannot hard delete: {noun} has {count} revision history {rows}. Revision history is append-only, "
            "so the record must stay; soft delete it instead."
        )
    entries = part_reference_count(db, company_id, part_id)
    if entries:
        named = "entry names" if entries == 1 else "entries name"
        return (
            f"Cannot hard delete: {entries} part change-log {named} this {noun.lower()}. The change log is a "
            "permanent record, so the record must stay; soft delete it instead."
        )
    links, records = laser_nest_part_reference_counts(db, company_id, part_id)
    if records:
        named = "entry names" if records == 1 else "entries name"
        return (
            f"Cannot hard delete: {records} laser nest part ledger {named} this {noun.lower()}. That ledger "
            "is a permanent traceability record, so the record must stay; soft delete it instead."
        )
    if links:
        rows = "row names" if links == 1 else "rows name"
        return (
            f"Cannot hard delete: {links} laser nest parts-table {rows} this {noun.lower()}. Soft delete it "
            "instead, so the nests that cut it keep saying so."
        )
    # Same-as groups (migration 145): ``part_same_as_members.part_id`` is a plain FK with no
    # ``ON DELETE``; unlinking (reasoned, audited) is the way out, and it accepts a deleted member.
    from app.services.part_same_as_service import same_as_hard_delete_refusal

    return same_as_hard_delete_refusal(db, company_id, part_id, noun)


def laser_nest_part_reference_counts(db: Session, company_id: int, part_id: int) -> Tuple[int, int]:
    """``(live parts-table rows, ledger rows)`` naming ``part_id`` as the cut part or the unit.

    ``laser_nest_parts`` and the append-only ``laser_nest_part_records`` (migration 143) carry
    ``part_id`` / ``unit_part_id`` as plain FKs with no ``ON DELETE``, so a physical part delete
    would fail at flush on Postgres (a 500) and orphan the rows on SQLite. Active company only.
    """
    from sqlalchemy import or_

    from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord

    links = (
        tenant_query(db, LaserNestPart, company_id)
        .filter(or_(LaserNestPart.part_id == part_id, LaserNestPart.unit_part_id == part_id))
        .count()
    )
    records = (
        tenant_query(db, LaserNestPartRecord, company_id)
        .filter(or_(LaserNestPartRecord.part_id == part_id, LaserNestPartRecord.unit_part_id == part_id))
        .count()
    )
    return links, records


def _history_labels(db: Session, company_id: int, part_id: int) -> List[str]:
    rows = (
        db.query(PartRevision.revision)
        .filter(PartRevision.company_id == company_id, PartRevision.part_id == part_id)
        .all()
    )
    return [label for (label,) in rows]


def _validated_eco_id(db: Session, company_id: int, eco_id: Optional[int]) -> Optional[int]:
    if eco_id is None:
        return None
    eco = tenant_query(db, EngineeringChangeOrder, company_id).filter(EngineeringChangeOrder.id == eco_id).first()
    if eco is None:
        raise HTTPException(status_code=404, detail="Engineering change order not found")
    return eco.id


class RevisionBump(NamedTuple):
    """What :func:`apply_part_revision_bump` wrote: the new history row and what the audit row needs."""

    row: PartRevision
    stored: str  # ``parts.revision`` as it was, stripped (may be blank on a legacy row)
    previous: str  # what the bump row records as its previous revision (blank reads as 'A')
    label: str
    reason: str
    baseline_seeded: bool
    source_document_id: Optional[int]
    eco_id: Optional[int]


def apply_part_revision_bump(
    db: Session,
    part: Part,
    new_revision: str,
    reason: str,
    actor: User,
    *,
    company_id: int,
    source_document_id: Optional[int] = None,
    eco_id: Optional[int] = None,
) -> RevisionBump:
    """Validate and WRITE a bump of ``part`` to ``new_revision`` -- everything but the audit row.

    ``part`` must already be the active company's live part, row-locked (``lock_live_part_or_404``).
    Raises ``HTTPException`` (422 / 404 / 409) before any write. Writes the lazy baseline row (first
    bump only), the bump row and ``parts.revision``, then flushes. Never commits.

    The caller MUST follow with :func:`log_part_revision_bump` in the same transaction (invariant 2).
    It is split from the audit so a composite verb (``POST /parts/{id}/change-log`` with a bump) can
    write and flush every row it adds -- taking each row's FK locks -- BEFORE the global audit-chain
    lock is taken (``audit_service``), so it never holds that lock while waiting on a row lock.
    """
    label = normalize_revision_label(new_revision)
    reason_text = normalize_reason(reason)
    current = (part.revision or "").strip()

    if same_revision_label(label, current):
        raise HTTPException(status_code=409, detail=f"Part {part.part_number} is already at revision {current}")

    history = _history_labels(db, company_id, part.id)
    if any(same_revision_label(label, used) for used in history):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Part {part.part_number} has already been at revision {label}; a revision label is never reused. "
                "Choose a new label."
            ),
        )

    # Referenced records: same company, and a drawing the caller may open -- the same 404 for
    # "missing", "another company's" and "above your access", so nothing about it leaks.
    document_id: Optional[int] = None
    if source_document_id is not None:
        document_id = visible_document_or_404(db, company_id, actor, source_document_id).id
    linked_eco_id = _validated_eco_id(db, company_id, eco_id)

    now = datetime.utcnow()
    seeded = False
    if not history:
        # Lazy baseline: the revision the part already carried, so the history starts from a
        # known value. ``current`` may be blank on a legacy row; the column default is 'A'.
        db.add(
            PartRevision(
                company_id=company_id,
                part_id=part.id,
                revision=current or "A",
                previous_revision=None,
                effective_at=now,
                reason=BASELINE_REASON,
                created_by=actor.id,
                created_at=now,
            )
        )
        seeded = True

    row = PartRevision(
        company_id=company_id,
        part_id=part.id,
        revision=label,
        previous_revision=current or "A",
        effective_at=now,
        reason=reason_text,
        source_document_id=document_id,
        eco_id=linked_eco_id,
        created_by=actor.id,
        created_at=now,
    )
    db.add(row)
    part.revision = label
    db.flush()
    return RevisionBump(
        row=row,
        stored=current,
        previous=current or "A",
        label=label,
        reason=reason_text,
        baseline_seeded=seeded,
        source_document_id=document_id,
        eco_id=linked_eco_id,
    )


def log_part_revision_bump(
    audit: AuditService,
    part: Part,
    bump: RevisionBump,
    *,
    company_id: int,
    extra_data: Optional[Dict[str, Any]] = None,
) -> None:
    """The REQUIRED audit row for a bump :func:`apply_part_revision_bump` just wrote.

    ``extra_data`` is merged into the row's ``extra_data`` (a composite verb names its own record
    there). Raises ``AuditWriteError`` when the row cannot be written; the caller rolls back.
    """
    audit.log_required(
        AuditService.ACTIONS["UPDATE"],
        "part",
        resource_id=part.id,
        resource_identifier=part.part_number,
        description=f"Part {part.part_number} revision changed from {bump.previous} to {bump.label}: {bump.reason}",
        old_values={"revision": bump.stored or None},
        new_values={"revision": bump.label},
        extra_data={
            "event": "part_revision_bump",
            "reason": bump.reason,
            "part_revision_id": bump.row.id,
            "baseline_seeded": bump.baseline_seeded,
            "source_document_id": bump.source_document_id,
            "eco_id": bump.eco_id,
            **(extra_data or {}),
        },
        company_id=company_id,
    )


def bump_part_revision(
    db: Session,
    part: Part,
    new_revision: str,
    reason: str,
    actor: User,
    *,
    company_id: int,
    audit: AuditService,
    source_document_id: Optional[int] = None,
    eco_id: Optional[int] = None,
) -> PartRevision:
    """Move ``part`` to ``new_revision``. THE only writer of ``parts.revision`` after create.

    :func:`apply_part_revision_bump` followed by :func:`log_part_revision_bump`. ``part`` must
    already be the active company's live part (``lock_live_part_or_404``). Raises
    ``HTTPException`` (422 / 404 / 409) before any write, and ``AuditWriteError`` when the required
    audit row cannot be written -- the caller rolls back (``required_audit``). Flushes; never
    commits. Returns the new history row.
    """
    bump = apply_part_revision_bump(
        db,
        part,
        new_revision,
        reason,
        actor,
        company_id=company_id,
        source_document_id=source_document_id,
        eco_id=eco_id,
    )
    log_part_revision_bump(audit, part, bump, company_id=company_id)
    return bump.row


def list_part_revisions(db: Session, company_id: int, part_id: int) -> List[PartRevisionResponse]:
    """A part's history, newest first (``effective_at``, then insertion order). Pure read.

    Resolves a SOFT-DELETED part too, deliberately: the history is a record, not a selection
    (invariant 3's records-vs-selection line), and ``GET /parts/{id}`` resolves it as well. The
    bump door is the half that refuses a tombstoned part. 404 for another company's part.
    """
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).first()
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND_DETAIL)
    rows: List[Tuple[PartRevision, Optional[str], Optional[str]]] = (
        db.query(PartRevision, User.first_name, User.last_name)
        .outerjoin(User, User.id == PartRevision.created_by)
        .filter(PartRevision.company_id == company_id, PartRevision.part_id == part.id)
        .order_by(PartRevision.effective_at.desc(), PartRevision.id.desc())
        .all()
    )
    result: List[PartRevisionResponse] = []
    for revision, first_name, last_name in rows:
        name = " ".join(piece for piece in (first_name, last_name) if piece) or None
        result.append(
            PartRevisionResponse(
                id=revision.id,
                part_id=revision.part_id,
                revision=revision.revision,
                previous_revision=revision.previous_revision,
                reason=revision.reason,
                effective_at=revision.effective_at,
                source_document_id=revision.source_document_id,
                eco_id=revision.eco_id,
                created_by=revision.created_by,
                created_by_name=name,
                created_at=revision.created_at,
            )
        )
    return result


__all__ = [
    "BASELINE_REASON",
    "REQUIRED_AUDIT_DETAIL",
    "USE_REVISION_DOOR_DETAIL",
    "RevisionBump",
    "apply_part_revision_bump",
    "assert_revision_unchanged",
    "bump_part_revision",
    "list_part_revisions",
    "lock_live_part_or_404",
    "log_part_revision_bump",
    "normalize_reason",
    "normalize_revision_label",
]
