"""A new customer revision of a part, and choosing which BOM revision it builds from (unit change log PR 7b, D18).

Two verbs, both a person's judgment, both one transaction with REQUIRED audit rows (the router
wraps each in ``app.api.audit_guard.required_audit``: a failed audit row rolls everything back
and answers 503), and both refuse ANY API token (``credentials.API_TOKEN_BOM_REVISION``), any
station / kiosk token and a badge-only session 403 before they read anything:

``create_customer_revision`` (``POST /parts/{part_id}/customer-revision``; Admin / Manager /
Supervisor -- the BOM-create roles, owner decision 5, 2026-12-11; the Engineering grant alone is
not enough):

1. locks the live part, resolves its ACTIVE BOM (409 when there is none -- the plain
   ``POST /parts/{id}/revision`` changes the label alone) and refuses 409 a label any BOM of the
   part already carries (deleted rows included: ``uq_boms_company_part_revision`` counts them);
2. moves the part to the new revision through THE revision door
   (``part_revision_service.apply_part_revision_bump``), so the new label is a recorded part
   revision (owner decision 6) -- every refusal the door has (label pattern, same label, a label
   ever used before) applies here;
3. copies the active BOM's header and every line, server-side, into a NEW BOM at the new label,
   ``status = draft`` and ``is_active = False``: lines are editable only on a draft, and the part
   keeps building from the old BOM until someone activates the new one. Every ``BOMItem`` column
   is copied except identity and timestamps (:data:`NOT_COPIED_LINE_COLUMNS`). Files attached to
   the BOM's lines (PR 3d) are documents on the COMPONENT part, not rows of the BOM, so they follow
   the copy by reference with nothing to copy;
4. the revision door itself (unit change log PR 11) carries forward every open all-units
   engineering change on the part to ``needs_reconfirmation``, one event each
   (``part_change_service.carry_forward_for_new_revision``; this-unit-only changes stay behind,
   owner decision 4). This door no longer carries on its own: every bump does. Audit order: the
   bump row, the carried STATUS_CHANGE rows, then the BOM CREATE row.

``copy_bom_to_current_revision`` (``POST /parts/{part_id}/bom-revision-copy``, unit change log
PR 9; the same roles and person-only gate as a customer revision): a part already moved to a new
revision by another door (the plain revision door, a unit change log bump of a sub-assembly) gets
its ACTIVE BOM copied to a DRAFT inactive BOM at its CURRENT recorded revision, through the same
copy core (:func:`copy_bom_to_label`). No bump, no carry-forward, no cascade; two compare-and-swap
fields stand in for the version column ``Part`` / ``BOM`` lack.

``activate_bom`` (``POST /bom/{bom_id}/activate``; Admin / Manager -- the release roles):
locks the part, refuses 409 anything but a RELEASED, not-yet-active BOM, clears the old active
BOM and FLUSHES before setting the new one (``uq_boms_company_part_active`` is a partial unique
index and cannot be deferred), then re-checks backflush readiness for every armed part whose
demand the BOM states (``armed_parts_affected_by_bom``) against the NEW structure and refuses 409
on any blocking diagnostic -- activation is a new way to change an armed part's inputs
(invariant 6). Before any of that it refuses 409, for EVERY part, a BOM with a line whose
component is deleted, inactive or not in the company (:func:`dead_component_lines`, PR 12b; the
release verb holds the same refusal, and the two copy verbs list such lines in their responses
without refusing -- a copy is a faithful record). The old BOM stays ``released``, inactive. Activation does not wait for the
re-confirmation checklist (owner decision 3) and never touches a work order: in-flight jobs keep
the BOM they were built from (``work_orders.bom_id``, owner decision 1).

Nothing here commits; the routers do.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_BOM_REVISION, is_api_token_credential, is_interactive_person
from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.schemas.bom_revision import (
    BOMActivateResponse,
    BOMRevisionCopyRequest,
    BOMRevisionCopyResponse,
    CustomerRevisionRequest,
    CustomerRevisionResponse,
    DeadComponentLine,
)
from app.schemas.part import PartResponse
from app.services.audit_service import AuditService
from app.services.bom_import_service import bom_identifier
from app.services.completion_inventory_service import (
    BACKFLUSH_BLOCKING,
    armed_parts_affected_by_bom,
    backflush_readiness_for_part,
)
from app.services.part_change_service import (
    BADGE_ONLY_DETAIL,
    INSUFFICIENT,
    is_badge_only_session,
)
from app.services.part_revision_service import (
    REVISION_LABEL_PATTERN,
    apply_part_revision_bump,
    lock_live_part_or_404,
    log_part_revision_bump,
    normalize_reason,
    normalize_revision_label,
    same_revision_label,
)

CUSTOMER_REVISION_AUDIT_DETAIL = (
    "The audit record for this new customer revision could not be saved; nothing was changed. Retry."
)
BOM_REVISION_COPY_AUDIT_DETAIL = "The audit record for this BOM copy could not be saved; nothing was changed. Retry."
ACTIVATE_AUDIT_DETAIL = "The audit record for activating this BOM could not be saved; nothing was changed. Retry."
ACTIVATION_RACE_DETAIL = (
    "Another BOM of this part was activated at the same time; nothing was changed. Reload and retry."
)
BOM_NOT_FOUND = "BOM not found"

# ``BOMItem`` columns a copy does NOT carry: identity, the owning BOM and the row timestamps. Every
# other column -- including one added later -- is copied, so a new line attribute cannot be lost
# silently by a customer revision (``test_every_line_column_is_copied`` pins the set).
NOT_COPIED_LINE_COLUMNS = frozenset({"id", "bom_id", "company_id", "created_at", "updated_at"})


def assert_bom_revision_person(user: Any) -> None:
    """Refuse an API token (its own text), any station / kiosk token and a badge-only session (403)."""
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_BOM_REVISION)
    if not is_interactive_person(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)
    if is_badge_only_session(user):
        raise HTTPException(status_code=403, detail=BADGE_ONLY_DETAIL)


def copied_line_columns() -> List[str]:
    """The ``BOMItem`` columns a customer-revision copy carries, in table order."""
    return [column.key for column in BOMItem.__table__.columns if column.key not in NOT_COPIED_LINE_COLUMNS]


def active_bom(db: Session, part: Part, company_id: int) -> Optional[BOM]:
    """The part's ACTIVE BOM (live, ``is_active``): the revision it builds from today, or None.

    The one service-level reader of that predicate (``work_orders._get_active_bom`` is an endpoint
    helper and is not imported into services). Tenant-scoped; newest first if a stale second active
    row ever exists.
    """
    return (
        tenant_query(db, BOM, company_id)
        .filter(BOM.part_id == part.id, BOM.is_active == True, BOM.is_deleted == False)  # noqa: E712
        .order_by(BOM.id.desc())
        .first()
    )


# --------------------------------------------------------------------------- BOM labels (PR 12a)
#
# Every door that writes ``boms.revision`` -- ``POST /bom/``, ``POST /bom/import``, the legacy
# ``POST /bom/import/commit``, the ``PUT /bom/{id}`` rename, and the two copy verbs here -- stores
# a label through :func:`normalize_bom_label`, and every door that can put a SECOND label beside an
# existing one (the rename and both copies) probes with :func:`assert_bom_label_free` under the
# part row lock. Unit Setup normalizes its own label through ``normalize_import_revision`` (a
# stricter pattern), so it is not a caller. Migration 147's ``uq_boms_company_part_revision_norm``
# is the database backstop: ``(company_id, part_id, upper(trim(revision)))``. Forward only:
# nothing rewrites an existing label (owner Q2).

# ``boms.revision`` is ``String(20)``: longer is a 422 here, never a database error at the flush.
BOM_LABEL_MAX_LENGTH = 20
BOM_LABEL_BLANK_DETAIL = "A BOM revision label cannot be blank."
BOM_LABEL_TOO_LONG_DETAIL = f"A BOM revision label must be {BOM_LABEL_MAX_LENGTH} characters or fewer."
# The one label-taken text: the 7b / PR 9 wording (pinned by ``test_bom_revision_copy``), now also
# the rename's (``PUT /bom/{id}``), including its IntegrityError backstop.
BOM_LABEL_TAKEN_DETAIL = "Part {number} already has a BOM at revision {label} (a deleted one counts: restore it)."


def normalize_bom_label(raw: str) -> str:
    """A BOM revision label as stored: every end whitespace stripped, upper-cased; **422** blank or over 20.

    Takes no ``None``: each door decides what a missing label means before calling (the importers
    keep their ``"A"`` fallback; the rename ignores an explicit null). No label pattern here (owner
    Q5): the first-BOM doors and the rename accept any label up to the column width; the two copy
    verbs keep the 1-5 letters-or-digits pattern they already enforce.
    """
    label = raw.strip().upper()
    if not label:
        raise HTTPException(status_code=422, detail=BOM_LABEL_BLANK_DETAIL)
    if len(label) > BOM_LABEL_MAX_LENGTH:
        raise HTTPException(status_code=422, detail=BOM_LABEL_TOO_LONG_DETAIL)
    return label


def bom_label_taken_detail(part_number: Optional[str], label: str) -> str:
    return BOM_LABEL_TAKEN_DETAIL.format(number=part_number, label=label)


def _bom_at_label(
    db: Session, part: Part, label: str, company_id: int, *, exclude_bom_id: Optional[int] = None
) -> Optional[BOM]:
    """Any BOM row of the part already carrying ``label`` -- tombstones included (both unique keys count them).

    Compares ``upper(trim(revision))``, the expression migration 147's index is built on, against
    the normalized ``label``. A NULL stored label never matches (NULLs are distinct under both keys).
    """
    query = tenant_query(db, BOM, company_id).filter(
        BOM.part_id == part.id, func.upper(func.trim(BOM.revision)) == label
    )
    if exclude_bom_id is not None:
        query = query.filter(BOM.id != exclude_bom_id)
    return query.first()


def assert_bom_label_free(
    db: Session, part: Part, label: str, company_id: int, *, exclude_bom_id: Optional[int] = None
) -> None:
    """**409** :data:`BOM_LABEL_TAKEN_DETAIL` when another BOM row of the part (deleted ones count) has ``label``.

    ``label`` must already be normalized (:func:`normalize_bom_label` or the revision pattern). Call
    it with the part row locked (``lock_live_part_or_404``): the lock serializes every door that can
    add a second label to a part, and the index is the backstop where the lock is absent (SQLite).
    """
    if _bom_at_label(db, part, label, company_id, exclude_bom_id=exclude_bom_id) is not None:
        raise HTTPException(status_code=409, detail=bom_label_taken_detail(part.part_number, label))


# How many dead lines a refusal names before it says "and N more" (the response lists every one).
DEAD_COMPONENT_DETAIL_LIMIT = 10
DEAD_COMPONENT_REMEDY = "Replace or remove these lines (or reactivate the part) first."


DeadComponentReason = Literal["deleted", "inactive", "not_in_company"]


def dead_component_reason(part: Any) -> Optional[DeadComponentReason]:
    """THE per-part dead-component reason (PR 12b; factored out for MRP in PR 14), or None when live.

    ``part`` is the component's row as read TENANT-SCOPED (a ``Part``, or any row carrying
    ``is_deleted`` / ``is_active``); ``None`` means no row in the company:

    * ``None`` -> ``not_in_company``;
    * ``is_deleted`` -> ``deleted``, tested first (soft delete also forces ``is_active = False``);
    * ``is_active`` anything but ``True`` (false or NULL) -> ``inactive``;
    * otherwise ``None`` (live).

    :func:`dead_component_lines` maps its rows through this, and its SQL ``WHERE`` states the same
    rule (SQL cannot call Python): ``test_mrp_retired_components`` holds the two together over the
    live / deleted / false / NULL / foreign matrix. Don't write a third copy.
    """
    if part is None:
        return "not_in_company"
    if part.is_deleted:
        return "deleted"
    if part.is_active is not True:
        return "inactive"
    return None


def tenant_component_parts(db: Session, part_ids: Iterable[Optional[int]], company_id: int) -> Dict[int, Part]:
    """``{part_id: Part}`` for BOM component ids, read TENANT-SCOPED in one query (PR 14).

    Never ``BOMItem.component_part``: that relationship joins on the foreign key alone and would
    materialise another company's part. A part that does not come back is absent from the map
    (feed ``None`` to :func:`dead_component_reason` for it). Dead rows ARE returned -- the caller
    decides what a deleted or inactive part means. The service-level twin of the endpoint helper
    ``bom.tenant_parts_by_id``.
    """
    ids = {int(pid) for pid in part_ids if pid}
    if not ids:
        return {}
    rows = db.query(Part).filter(Part.id.in_(ids), Part.company_id == company_id).all()
    return {row.id: row for row in rows}


def dead_component_lines(db: Session, bom: BOM, company_id: int) -> List[DeadComponentLine]:
    """The lines of ``bom`` whose component part is deleted, inactive or not in ``company_id`` (PR 12b).

    THE one predicate behind the copy warnings, the release refusal and the activate refusal. One
    tenant-scoped query: the BOM's lines (``company_id`` = the active company) LEFT joined to
    ``parts`` on the id AND the active company, so another tenant's part is never materialised:

    * no part row in this company -> ``not_in_company``, with NO part id and NO part number (never
      name another tenant's row -- the backflush foreign-component diagnostic is the precedent);
    * ``is_deleted`` -> ``deleted``, tested FIRST (soft delete also forces ``is_active = False``);
    * ``is_active`` false or NULL -> ``inactive`` (a NULL reads as not active, as the parts pickers read it).

    Pure read, in ``(item_number, id)`` order.
    """
    rows = (
        db.query(
            BOMItem.id,
            BOMItem.item_number,
            BOMItem.find_number,
            Part.id.label("part_id"),
            Part.part_number,
            Part.is_deleted,
            Part.is_active,
        )
        .outerjoin(Part, and_(Part.id == BOMItem.component_part_id, Part.company_id == company_id))
        .filter(BOMItem.bom_id == bom.id, BOMItem.company_id == company_id)
        .filter(
            or_(
                Part.id.is_(None),
                Part.is_deleted == True,  # noqa: E712
                # IS NOT TRUE: false and NULL both count as inactive (owner Q1), on Postgres and SQLite.
                Part.is_active.is_not(True),
            )
        )
        .order_by(BOMItem.item_number, BOMItem.id)
        .all()
    )
    lines: List[DeadComponentLine] = []
    for row in rows:
        reason = dead_component_reason(None if row.part_id is None else row)
        if reason is None:  # pragma: no cover - the WHERE above admits dead rows only
            continue
        if reason == "not_in_company":
            lines.append(
                DeadComponentLine(
                    bom_item_id=row.id,
                    item_number=row.item_number,
                    find_number=row.find_number,
                    reason="not_in_company",
                )
            )
            continue
        lines.append(
            DeadComponentLine(
                bom_item_id=row.id,
                item_number=row.item_number,
                find_number=row.find_number,
                component_part_id=row.part_id,
                component_part_number=row.part_number,
                reason=reason,
            )
        )
    return lines


def _dead_line_phrase(line: DeadComponentLine) -> str:
    where = f"line {line.item_number}" if line.item_number is not None else "a line"
    if line.reason == "not_in_company":
        return f"{where} names a part that is not in this company"
    kind = "a deleted part" if line.reason == "deleted" else "an inactive part"
    return f"{where} ({line.component_part_number}) is {kind}"


def dead_component_detail(lines: List[DeadComponentLine], *, lead: str) -> str:
    """One plain 409 string naming at most :data:`DEAD_COMPONENT_DETAIL_LIMIT` dead lines.

    ``lead`` says what is refused (e.g. ``"BOM rev B cannot be released"``). Plain text, not a
    structured detail, so the existing client toasts render it verbatim.
    """
    shown = "; ".join(_dead_line_phrase(line) for line in lines[:DEAD_COMPONENT_DETAIL_LIMIT])
    more = len(lines) - DEAD_COMPONENT_DETAIL_LIMIT
    if more > 0:
        shown += f"; and {more} more"
    return f"{lead}: {shown}. {DEAD_COMPONENT_REMEDY}"


def assert_no_dead_component_lines(db: Session, bom: BOM, company_id: int, *, lead: str) -> None:
    """409 :func:`dead_component_detail` when ``bom`` has any dead component line; no override (owner Q6)."""
    lines = dead_component_lines(db, bom, company_id)
    if lines:
        raise HTTPException(status_code=409, detail=dead_component_detail(lines, lead=lead))


def copy_bom_to_label(db: Session, source: BOM, label: str, user: Any, *, company_id: int) -> Tuple[BOM, int]:
    """THE BOM copy: a new DRAFT, INACTIVE header at ``label`` and every line of ``source``.

    The one writer behind both copy doors (``create_customer_revision`` and
    ``copy_bom_to_current_revision``), so a ``BOMItem`` column cannot be carried by one door and
    dropped by the other. The header copies ``description`` and ``bom_type``; effectivity and the
    approval stamps are not carried (a copy is an unapproved draft). Lines are copied in
    ``(item_number, id)`` order through :func:`copied_line_columns`. Files attached to the lines
    belong to the component parts and follow by reference. Flushes, never commits; the caller has
    already validated the label and written no audit row yet. Returns the new header and the line count.
    """
    new_bom = BOM(
        company_id=company_id,
        part_id=source.part_id,
        revision=label,
        description=source.description,
        bom_type=source.bom_type,
        status="draft",
        is_active=False,
        created_by=user.id,
    )
    db.add(new_bom)
    db.flush()
    lines = (
        tenant_query(db, BOMItem, company_id)
        .filter(BOMItem.bom_id == source.id)
        .order_by(BOMItem.item_number, BOMItem.id)
        .all()
    )
    columns = copied_line_columns()
    for line in lines:
        db.add(
            BOMItem(bom_id=new_bom.id, company_id=company_id, **{column: getattr(line, column) for column in columns})
        )
    db.flush()
    return new_bom, len(lines)


def create_customer_revision(
    db: Session,
    part_id: int,
    payload: CustomerRevisionRequest,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> CustomerRevisionResponse:
    """Bump the part to the customer's new revision (which sends its open all-units engineering changes back
    for re-confirmation) and copy its active BOM to a DRAFT inactive BOM at that label. See the module docstring.
    """
    assert_bom_revision_person(user)
    label = normalize_revision_label(payload.new_revision)
    reason = normalize_reason(payload.reason)

    part = lock_live_part_or_404(db, company_id, part_id)
    source = active_bom(db, part, company_id)
    if source is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Part {part.part_number} has no active BOM to copy to revision {label}. Change the revision alone "
                "with New revision, or give the part a BOM first."
            ),
        )
    assert_bom_label_free(db, part, label, company_id)

    # 1. The revision door: validation, history rows, parts.revision and the carry-forward of the
    #    part's open all-units engineering changes (PR 11: the one seam). Flushed, not yet audited.
    bump = apply_part_revision_bump(
        db,
        part,
        label,
        reason,
        user,
        company_id=company_id,
        carry_source="customer_revision",
        source_document_id=payload.source_document_id,
        eco_id=payload.eco_id,
    )
    carried_ids = [entry.id for entry, _ in bump.carried]

    # 2. The copy: a DRAFT, INACTIVE header at the new label and every line.
    new_bom, line_count = copy_bom_to_label(db, source, label, user, company_id=company_id)

    # 3. Required audit rows, LAST: every row above is flushed before the global chain lock is taken.
    #    The bump row and the carried STATUS_CHANGE rows (log_part_revision_bump), then the BOM CREATE row.
    log_part_revision_bump(
        audit,
        part,
        bump,
        company_id=company_id,
        extra_data={"customer_revision": True, "source_bom_id": source.id, "new_bom_id": new_bom.id},
    )
    audit.log_required(
        AuditService.ACTIONS["CREATE"],
        "bom",
        resource_id=new_bom.id,
        resource_identifier=bom_identifier(part.part_number, label),
        description=(
            f"Copied BOM rev {source.revision or '?'} of part {part.part_number} to a draft BOM at new customer "
            f"revision {label} ({line_count} lines)"
        ),
        new_values={"revision": label, "status": "draft", "is_active": False, "line_count": line_count},
        extra_data={
            "event": "customer_revision_copy",
            "source_bom_id": source.id,
            "source_bom_revision": source.revision,
            "part_revision_id": bump.row.id,
            "line_count": line_count,
            "carried_forward_entry_ids": carried_ids,
            "reason": reason,
        },
        company_id=company_id,
    )

    db.flush()
    return CustomerRevisionResponse(
        part=PartResponse.model_validate(part),
        part_id=part.id,
        part_number=part.part_number,
        previous_revision=bump.previous,
        revision=label,
        part_revision_id=bump.row.id,
        source_bom_id=source.id,
        source_bom_revision=source.revision,
        new_bom_id=new_bom.id,
        copied_line_count=line_count,
        carried_forward_entry_ids=carried_ids,
        dead_component_lines=dead_component_lines(db, new_bom, company_id),
    )


def copy_bom_to_current_revision(
    db: Session,
    part_id: int,
    payload: BOMRevisionCopyRequest,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> BOMRevisionCopyResponse:
    """Copy a part's ACTIVE BOM to a DRAFT inactive BOM at the part's CURRENT recorded revision.

    For a part already moved to a new revision by another door (``POST /parts/{id}/revision``, a
    unit change log bump of a sub-assembly) and left without a BOM at that label. The target label
    is always ``parts.revision`` -- never a free label -- so the new BOM sits at a recorded part
    revision (owner decision 6) without a bump. No bump, no ``PartRevision`` row, no carry-forward
    (it is not a revision event), no cascade (only this part's lines; no parent or child BOM is
    touched), no work order touched.

    Two compare-and-swap checks stand in for the version column ``Part`` and ``BOM`` do not have:
    ``expected_revision`` (the part revision the person saw, compared trimmed and case-folded) and
    the optional ``source_bom_id`` (the active BOM the person saw). Every refusal is raised before
    the first write; the one required audit row is written last.
    """
    assert_bom_revision_person(user)
    reason = normalize_reason(payload.reason)

    part = lock_live_part_or_404(db, company_id, part_id)
    number = part.part_number
    raw = part.revision or ""
    if not same_revision_label(payload.expected_revision, raw):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Part {number} is now at revision {raw.strip() or '(blank)'}, not "
                f"{payload.expected_revision.strip()}. Reload and retry."
            ),
        )
    # The part's own label: never normalize_revision_label (its 422 names a field this verb does
    # not have) and never a blank read as "A" -- a label nobody recorded is not guessed.
    label = raw.strip().upper()
    if not REVISION_LABEL_PATTERN.match(label):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Part {number}'s recorded revision '{raw}' is not a valid revision label (1-5 letters or digits). "
                "Move it to a valid revision with New revision first."
            ),
        )

    source = active_bom(db, part, company_id)
    if source is None:
        raise HTTPException(status_code=409, detail=f"Part {number} has no active BOM to copy.")
    if payload.source_bom_id is not None and payload.source_bom_id != source.id:
        raise HTTPException(status_code=409, detail=f"The active BOM of {number} changed. Reload and retry.")
    if same_revision_label(source.revision, label):
        raise HTTPException(
            status_code=409,
            detail=f"The active BOM of {number} is already Rev {label}; there is nothing to copy.",
        )
    assert_bom_label_free(db, part, label, company_id)

    new_bom, line_count = copy_bom_to_label(db, source, label, user, company_id=company_id)

    # The required audit row, LAST: the copy is flushed before the global chain lock is taken.
    audit.log_required(
        AuditService.ACTIONS["CREATE"],
        "bom",
        resource_id=new_bom.id,
        resource_identifier=bom_identifier(number, label),
        description=(
            f"Copied BOM rev {source.revision or '?'} of part {number} to a draft BOM at its current "
            f"revision {label} ({line_count} lines)"
        ),
        new_values={"revision": label, "status": "draft", "is_active": False, "line_count": line_count},
        extra_data={
            "event": "bom_revision_copy",
            "source_bom_id": source.id,
            "source_bom_revision": source.revision,
            "part_revision": label,
            "line_count": line_count,
            "reason": reason,
        },
        company_id=company_id,
    )
    db.flush()
    return BOMRevisionCopyResponse(
        part_id=part.id,
        part_number=number,
        revision=label,
        source_bom_id=source.id,
        source_bom_revision=source.revision,
        new_bom_id=new_bom.id,
        copied_line_count=line_count,
        status="draft",
        is_active=False,
        dead_component_lines=dead_component_lines(db, new_bom, company_id),
    )


def activate_bom(db: Session, bom_id: int, user: Any, *, company_id: int, audit: AuditService) -> BOMActivateResponse:
    """Make a RELEASED BOM the one its part builds from; the previous active BOM stays released, inactive.

    Raises 404 / 409 before any write, and 409 (with the flips flushed -- the router rolls back)
    when an armed part's re-checked backflush readiness is blocking. See the module docstring.

    Any released, inactive BOM of the part may be activated, including one at a label other than
    ``parts.revision`` -- a rollback to the previous revision's structure is a legitimate move. It
    is not refused; the audit row carries ``part_revision`` and ``part_revision_differs`` and the
    response says so, so the part's recorded revision and the BOM it builds from never disagree
    silently.
    """
    assert_bom_revision_person(user)
    bom = tenant_query(db, BOM, company_id).filter(BOM.id == bom_id, BOM.is_deleted == False).first()  # noqa: E712
    if bom is None:
        raise HTTPException(status_code=404, detail=BOM_NOT_FOUND)
    part = lock_live_part_or_404(db, company_id, bom.part_id)
    # Re-read under the part lock: a concurrent activate or delete may have moved it.
    bom = (
        tenant_query(db, BOM, company_id)
        .filter(BOM.id == bom_id, BOM.is_deleted == False)  # noqa: E712
        .populate_existing()
        .first()
    )
    if bom is None:
        raise HTTPException(status_code=404, detail=BOM_NOT_FOUND)
    identifier = bom_identifier(part.part_number, bom.revision)
    if bom.status != "released":
        raise HTTPException(
            status_code=409,
            detail=(
                f"Only a released BOM can become the BOM part {part.part_number} builds from (rev {bom.revision} "
                f"is '{bom.status}'). Release it first."
            ),
        )
    if bom.is_active:
        raise HTTPException(status_code=409, detail=f"BOM rev {bom.revision} is already the active BOM of this part.")
    # PR 12b: every part, armed or not, BEFORE the old active BOM is cleared -- a component
    # deleted or deactivated between release and activate is caught here and nothing changes.
    assert_no_dead_component_lines(
        db, bom, company_id, lead=f"BOM rev {bom.revision} cannot become the active BOM of part {part.part_number}"
    )

    # Every other active row of the part (a tombstone carrying a stale is_active included): cleared
    # and FLUSHED before the new row is set, or the partial unique index refuses mid-transaction.
    previous = (
        tenant_query(db, BOM, company_id)
        .filter(BOM.part_id == part.id, BOM.id != bom.id, BOM.is_active == True)  # noqa: E712
        .order_by(BOM.id)
        .populate_existing()
        .all()
    )
    for row in previous:
        row.is_active = False
    db.flush()
    bom.is_active = True
    db.flush()

    # Invariant 6: the backflush gate ran against the OLD structure. Re-check every armed part this
    # BOM states demand for, now that the new structure is the one it would explode.
    armed = armed_parts_affected_by_bom(db, bom, company_id=company_id)
    refusals: List[str] = []
    for armed_part in armed:
        blockers = [
            d
            for d in backflush_readiness_for_part(db, armed_part, company_id=company_id)
            if d.severity == BACKFLUSH_BLOCKING
        ]
        for blocker in blockers:
            refusals.append(f"{armed_part.part_number}: {blocker.detail}")
    if refusals:
        raise HTTPException(
            status_code=409,
            detail=(
                f"BOM rev {bom.revision} cannot become the active BOM: parts armed for automatic backflush would "
                "build from it and it does not pass their readiness check. Fix the BOM or turn backflush off first. "
                + "; ".join(refusals)
            ),
        )
    armed_numbers = [p.part_number or f"part {p.id}" for p in armed]
    # A BOM at a label other than the part's recorded revision is a deliberate rollback (e.g. back
    # to rev 0 while the part says rev 1) and is allowed; the disagreement is put on the record.
    part_revision = (part.revision or "").strip() or None
    revision_differs = (bom.revision or "").strip().upper() != (part_revision or "").upper()

    # Required audit rows, after every flip is flushed.
    for row in previous:
        audit.log_required(
            AuditService.ACTIONS["UPDATE"],
            "bom",
            resource_id=row.id,
            resource_identifier=bom_identifier(part.part_number, row.revision),
            description=(
                f"BOM rev {row.revision or '?'} of part {part.part_number} is no longer the active BOM "
                f"(rev {bom.revision} activated)"
            ),
            old_values={"is_active": True},
            new_values={"is_active": False},
            extra_data={"event": "bom_deactivated", "replaced_by_bom_id": bom.id},
            company_id=company_id,
        )
    audit.log_required(
        AuditService.ACTIONS["UPDATE"],
        "bom",
        resource_id=bom.id,
        resource_identifier=identifier,
        description=f"BOM rev {bom.revision or '?'} of part {part.part_number} is now the active BOM",
        old_values={"is_active": False},
        new_values={"is_active": True},
        extra_data={
            "event": "bom_activated",
            "previous_bom_ids": [row.id for row in previous],
            "part_revision": part_revision,
            **({"part_revision_differs": True} if revision_differs else {}),
            **({"backflush_armed_parts": armed_numbers, "backflush_rechecked": True} if armed else {}),
        },
        company_id=company_id,
    )
    first_previous = previous[0] if previous else None
    return BOMActivateResponse(
        bom_id=bom.id,
        part_id=part.id,
        revision=bom.revision,
        is_active=True,
        previous_bom_id=first_previous.id if first_previous else None,
        previous_bom_revision=first_previous.revision if first_previous else None,
        backflush_armed_parts=armed_numbers,
        part_revision=part_revision,
        part_revision_differs=revision_differs,
    )


def newer_active_bom_warning(db: Session, work_order: Any, company_id: int) -> Optional[str]:
    """The planner's warning when a copied job keeps a BOM that is no longer the part's active one.

    Owner decision 2 (2026-12-11): a duplicate or a template use of a job built from an older
    revision KEEPS that job's BOM (``work_order_duplicate_service._carry_bom_pin``), with a warning
    that a newer revision exists. None when the pin is the active BOM, when there is no pin, or
    when the part has no active BOM at all. Pure read.
    """
    bom_id = getattr(work_order, "bom_id", None)
    part_id = getattr(work_order, "part_id", None)
    if bom_id is None or part_id is None:
        return None
    pinned = tenant_query(db, BOM, company_id).filter(BOM.id == bom_id).first()
    if pinned is None or pinned.is_active:
        return None
    active = (
        tenant_query(db, BOM, company_id)
        .filter(BOM.part_id == part_id, BOM.is_active == True, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if active is None:
        return None
    part_number = tenant_query(db, Part, company_id).filter(Part.id == part_id).with_entities(Part.part_number).scalar()
    return (
        f"This work order builds from BOM revision {pinned.revision} of part {part_number}, kept from the job it was "
        f"copied from; revision {active.revision} is now the part's active BOM. Create a new work order for the part "
        f"to build revision {active.revision}."
    )
