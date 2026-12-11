"""The part change log (migration 142): recorded engineering changes and floor suggestions per part.

Thin: validate, call ``services/part_change_service.py`` (the one writer), return a schema. Every
write is wrapped in ``required_audit`` (503, nothing saved, when the audit row cannot be written)
and translates a lost version race to 409. Every write refuses an API token 403 before it reads
anything. Reads are open to anyone who can open the part.

``POST /part-change-log`` takes an optional ``request_key``: a replay by the same author answers 200
with the entry it created (nothing written), anyone else 409 -- including when two requests race
past the service's lookup and the partial unique index catches the second one.
"""

from typing import Callable, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user
from app.db.database import get_db
from app.models.part_change import REQUEST_KEY_UNIQUE_INDEX, PartChangeEntry
from app.models.user import User
from app.schemas.part_change import (
    EntryKind,
    PartBomChangeCreate,
    PartChangeEntryCreate,
    PartChangeEntryDetail,
    PartChangeEntryList,
    PartChangeEntryUpdate,
    PartChangeImplementedRequest,
    PartChangeRespondRequest,
    PartChangeSupersedeRequest,
    PartChangeVerifyRequest,
    PartChangeWithdrawRequest,
)
from app.services import part_change_service as service
from app.services.audit_service import AuditService

router = APIRouter()

BASE = "/part-change-log"


def _is_request_key_collision(exc: IntegrityError) -> bool:
    """The partial unique index on (company_id, request_key): Postgres names it, SQLite names its columns."""
    text = str(getattr(exc, "orig", exc))
    return REQUEST_KEY_UNIQUE_INDEX in text or "part_change_entries.request_key" in text


def _is_part_revision_collision(exc: IntegrityError) -> bool:
    """``uq_part_revisions_company_part_revision``: two bumps of one part met (Postgres names it, SQLite its columns)."""
    text = str(getattr(exc, "orig", exc))
    return (
        "uq_part_revisions_company_part_revision" in text
        or "part_revisions.company_id, part_revisions.part_id, part_revisions.revision" in text
    )


def _commit(
    db: Session,
    operation: Callable[[], service.RecordResult],
    *,
    replay: Optional[Callable[[], Optional[PartChangeEntry]]] = None,
) -> Tuple[PartChangeEntry, bool]:
    try:
        with required_audit(db, service.REQUIRED_AUDIT_DETAIL):
            result = operation()
            db.commit()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=service.STALE_DETAIL) from exc
    except IntegrityError as exc:
        db.rollback()
        if replay is not None and _is_request_key_collision(exc):
            # A concurrent create with the same key won the race: answer as its replay (same author)
            # or 409 (anyone else) -- never a second row.
            existing = replay()
            if existing is not None:
                return existing, False
        if _is_part_revision_collision(exc):
            # A component bump met a concurrent bump of the same part (the row lock serializes them
            # on Postgres; SQLite ignores it). Nothing was saved.
            raise HTTPException(status_code=409, detail=service.REVISION_RACE_DETAIL) from exc
        # A constraint the service's pre-checks did not catch (usually a concurrent write on a linked
        # record): "refresh the entry" would be the wrong advice, so say what actually happened.
        raise HTTPException(status_code=409, detail=service.CONFLICT_DETAIL) from exc
    return result.entry, result.created


def _write(db: Session, company_id: int, user: User, operation: Callable[[], PartChangeEntry]) -> PartChangeEntryDetail:
    entry, _ = _commit(db, lambda: service.RecordResult(operation(), True))
    return service.entry_detail(db, company_id, user, entry.id)


def _list(
    db: Session,
    company_id: int,
    user: User,
    *,
    part_id: Optional[int],
    revision: Optional[str],
    find_number: Optional[str],
    component_part_id: Optional[int],
    kind: Optional[str],
    status: Optional[List[str]],
    work_order_id: Optional[int],
    unit_number: Optional[str],
    open_only: bool,
    search: Optional[str],
    skip: int,
    limit: int,
) -> PartChangeEntryList:
    return service.list_entries(
        db,
        company_id,
        user,
        part_id=part_id,
        revision=revision,
        find_number=find_number,
        component_part_id=component_part_id,
        kind=kind,
        statuses=service.validate_status_filter(status),
        work_order_id=work_order_id,
        unit_number=unit_number,
        open_only=open_only,
        search=search,
        skip=skip,
        limit=limit,
    )


@router.get("/parts/{part_id}/change-log", response_model=PartChangeEntryList)
def list_part_change_log(
    part_id: int,
    revision: Optional[str] = Query(None, max_length=20, description="Only entries recorded at this part revision"),
    find_number: Optional[str] = Query(None, max_length=20, description="Only entries on this BOM find number"),
    component_part_id: Optional[int] = Query(None, ge=1),
    kind: Optional[EntryKind] = Query(None),
    status: Optional[List[str]] = Query(None, description="One or more statuses"),
    work_order_id: Optional[int] = Query(None, ge=1, description="Recorded or verified on this work order"),
    unit_number: Optional[str] = Query(None, max_length=50, description="Recorded for or verified on this unit"),
    open_only: bool = Query(False, description="Only unverified changes and undecided / unimplemented suggestions"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List one part's change log: recorded engineering changes and floor suggestions, newest first.

    Paged (``skip`` / ``limit``). Returns ``{items, total, status_counts}``; ``status_counts`` counts
    every status under the other filters, so a status chip shows how many it would select. A
    soft-deleted part's log is still readable. 404 for a part that is not in your company.
    """
    service.part_for_read_or_404(db, company_id, part_id)
    return _list(
        db,
        company_id,
        current_user,
        part_id=part_id,
        revision=revision,
        find_number=find_number,
        component_part_id=component_part_id,
        kind=kind,
        status=status,
        work_order_id=work_order_id,
        unit_number=unit_number,
        open_only=open_only,
        search=None,
        skip=skip,
        limit=limit,
    )


@router.post("/parts/{part_id}/change-log", response_model=PartChangeEntryDetail, status_code=201)
def record_part_bom_change(
    part_id: int,
    payload: PartBomChangeCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record an engineering change from a line of this part's BOM, optionally bumping that line's component.

    Admin / Manager or the Engineering grant. Works on a released BOM too (the BOM line itself is not
    changed). The entry is recorded on THIS part at its current revision, with the line's find number
    and component taken from the line (``bom_item_id``; 404 when the line is not on this part's live
    BOM, 422 when its component is this part). ``document_id`` must be a document you can open (404)
    and belong to this part, to the line's component or to no part (422).

    ``bump`` moves the line's COMPONENT -- never this part -- to ``new_revision`` (1-5 letters or
    digits, never one it has had: 422 / 409), with its own required ``reason``, citing the entry's
    document and ECO. Refused when the component's revision is no longer ``expected_current_revision``
    (409), when it is customer-supplied (422), and when another assembly also uses it and is not in
    ``confirm_used_on_part_ids`` (409 naming them). Without ``bump`` this is ``POST /part-change-log``
    for an engineering change on that line.

    Everything commits together: if either required audit row cannot be saved, nothing is (503).
    ``request_key`` makes a retry safe (the same person gets the same entry back with 200, nothing
    written twice). Not available to API tokens (403) or a badge-only kiosk session (403), and not an
    MCP tool.
    """
    entry, created = _commit(
        db,
        lambda: service.record_bom_change(db, part_id, payload, current_user, company_id=company_id, audit=audit),
        replay=(
            (lambda: service.replayed_bom_change(db, company_id, current_user, part_id, payload))
            if payload.request_key
            else None
        ),
    )
    if not created:
        response.status_code = 200
    return service.entry_detail(db, company_id, current_user, entry.id)


@router.get(BASE, response_model=PartChangeEntryList)
def list_change_log(
    part_id: Optional[int] = Query(None, ge=1),
    search: Optional[str] = Query(None, max_length=200, description="Text in the title, description or find number"),
    revision: Optional[str] = Query(None, max_length=20),
    find_number: Optional[str] = Query(None, max_length=20),
    component_part_id: Optional[int] = Query(None, ge=1),
    kind: Optional[EntryKind] = Query(None),
    status: Optional[List[str]] = Query(None),
    work_order_id: Optional[int] = Query(None, ge=1),
    unit_number: Optional[str] = Query(None, max_length=50),
    open_only: bool = Query(False),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List the company-wide part change log, newest first, with the same filters as a part's log.

    Returns ``{items, total, status_counts}``. ``search`` matches the title, description or find number.
    """
    return _list(
        db,
        company_id,
        current_user,
        part_id=part_id,
        revision=revision,
        find_number=find_number,
        component_part_id=component_part_id,
        kind=kind,
        status=status,
        work_order_id=work_order_id,
        unit_number=unit_number,
        open_only=open_only,
        search=search,
        skip=skip,
        limit=limit,
    )


@router.get(BASE + "/{entry_id}", response_model=PartChangeEntryDetail)
def get_change_log_entry(
    entry_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get one change-log entry (``CL-0001``) with its full event history, oldest first."""
    return service.entry_detail(db, company_id, current_user, entry_id)


@router.post(BASE, response_model=PartChangeEntryDetail, status_code=201)
def record_change_log_entry(
    payload: PartChangeEntryCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record an engineering change or raise a floor suggestion against a part.

    ``kind = engineering_change``: Admin / Manager or the Engineering grant; it starts ``recorded``.
    ``kind = floor_suggestion``: any person signed in to the app; it starts ``open``. The entry
    snapshots the part's current revision (and a linked component's). Every linked id must be your
    company's (404). Not available to API tokens (403); a badge-only kiosk session may raise a floor
    suggestion but not record an engineering change (403).

    ``request_key`` (optional, 8-80 of ``A-Z a-z 0-9 _ -``) makes the call safe to retry: the same
    person re-sending the same key gets the entry it created back with 200 and nothing is written
    again; a key someone else used (or used for another part or kind) is 409.
    """
    entry, created = _commit(
        db,
        lambda: service.record_entry_result(db, payload, current_user, company_id=company_id, audit=audit),
        replay=(lambda: service.replayed_entry(db, company_id, current_user, payload)) if payload.request_key else None,
    )
    if not created:
        response.status_code = 200
    return service.entry_detail(db, company_id, current_user, entry.id)


@router.patch(BASE + "/{entry_id}", response_model=PartChangeEntryDetail)
def edit_change_log_entry(
    entry_id: int,
    payload: PartChangeEntryUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Edit an entry's text or links while it is ``recorded`` / ``open`` (Admin / Manager or Engineering grant).

    Only the fields sent change; ``null`` clears a link. ``expected_version`` must match (409).
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.edit_entry(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/respond", response_model=PartChangeEntryDetail)
def respond_to_change_log_entry(
    entry_id: int,
    payload: PartChangeRespondRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Respond to a floor suggestion and optionally decide it (``under_review`` / ``approved`` / ``rejected``).

    Admin / Manager or the Engineering grant.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.respond(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/implemented", response_model=PartChangeEntryDetail)
def mark_change_log_entry_implemented(
    entry_id: int,
    payload: PartChangeImplementedRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Close a floor suggestion as implemented by an engineering change on the same part (not withdrawn).

    Admin / Manager or the Engineering grant.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.mark_implemented(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/verify", response_model=PartChangeEntryDetail)
def verify_change_log_entry(
    entry_id: int,
    payload: PartChangeVerifyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Mark an engineering change production-verified on a unit built on a work order for this part.

    Supervisor, Quality, Admin or Manager -- never the person who recorded or edited the change, and
    never from a badge-only kiosk session (403). The work order must be live and released, and be for
    this part, for the change's component, or the laser work order carrying the change's nest; one
    that finished before the change was recorded is refused (422). A given ``unit_number`` must equal
    its unit, and a ``this_unit_only`` change must be verified on its own unit (422).
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.verify(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/withdraw", response_model=PartChangeEntryDetail)
def withdraw_change_log_entry(
    entry_id: int,
    payload: PartChangeWithdrawRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Withdraw an engineering change, with a reason. Nothing is deleted; the entry stays on the log.

    Admin / Manager or the Engineering grant. A floor suggestion is rejected through respond instead.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.withdraw(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/supersede", response_model=PartChangeEntryDetail)
def supersede_change_log_entry(
    entry_id: int,
    payload: PartChangeSupersedeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Mark an engineering change superseded, with a reason and optionally the change that replaces it.

    Admin / Manager or the Engineering grant.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.supersede(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )
