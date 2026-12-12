"""Same-as groups (unit change log PR 10a, migration 145): parts a person asserted are the identical
physical item on different units.

Thin: validate, call ``services/part_same_as_service.py`` (the one writer), return a schema. Both
writes are wrapped in ``required_audit`` (503, nothing saved, when an audit row cannot be written)
and map a lost race (``IntegrityError`` / ``StaleDataError``) to 409 after a rollback. Both refuse
every API token 403 before they read anything, and neither is an MCP tool
(``app.mcp.catalog.PART_SAME_AS_OPERATIONS``). The two reads are open to anyone who can open the part.

Its own router (mounted under ``/parts``) so ``parts.py`` is not touched by the verbs.
"""

from typing import Callable, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user
from app.db.database import get_db
from app.models.user import User
from app.schemas.part_same_as import (
    CANDIDATE_DEFAULT_LIMIT,
    CANDIDATE_MAX_LIMIT,
    PartSameAsCandidateList,
    PartSameAsLinkRequest,
    PartSameAsRead,
    PartSameAsUnlinkRequest,
)
from app.services import part_same_as_service as service
from app.services.audit_service import AuditService

router = APIRouter()

T = TypeVar("T")


def _commit(db: Session, operation: Callable[[], T]) -> T:
    try:
        with required_audit(db, service.REQUIRED_AUDIT_DETAIL):
            result = operation()
            db.commit()
    except (IntegrityError, StaleDataError) as exc:
        # A concurrent link or unlink slipped past the row locks (SQLite ignores FOR UPDATE): the
        # member unique key or the group's version caught it. Nothing was saved.
        db.rollback()
        raise HTTPException(status_code=409, detail=service.CONFLICT_DETAIL) from exc
    return result


@router.get("/{part_id}/same-as", response_model=PartSameAsRead)
def get_part_same_as(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """The part's same-as group: the parts a person asserted are the identical physical item.

    Returns ``{part_id, group}``; ``group`` is null when the part is in no group, else its ``id``,
    ``version`` (send it back on a link or unlink) and every member with its part number, revision,
    units (the live assemblies that use it), the reason it was linked, and ``is_active`` /
    ``is_deleted`` flags (a deactivated or deleted member stays in its group). Pure read. A
    soft-deleted part's group is still readable; 404 for a part that is not in your company.
    """
    return service.group_for_part(db, company_id, part_id)


@router.get("/{part_id}/same-as/candidates", response_model=PartSameAsCandidateList)
def list_part_same_as_candidates(
    part_id: int,
    limit: int = Query(CANDIDATE_DEFAULT_LIMIT, ge=1, le=CANDIDATE_MAX_LIMIT),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Parts that MAY be linked to this one, each with the hints that match. Hints only. Pure read.

    Only live, active, manufactured parts the link would accept: not on a common assembly with this
    part, not another customer's, not already in its group. ``signals`` lists what matches -- same
    ``customer``, ``name``, ``find_number`` on its BOM line, ``splice_group``, ``customer_part_number``
    -- and a candidate needs one other than ``customer``. Nothing is proposed or ranked: rows are in
    part-number order, cut at ``limit`` (default 25, max 100) with ``total`` and ``truncated``. A
    matching hint never means the parts ARE the same item; a person decides. ``blocked_reason`` says
    why this part itself cannot be linked (then ``items`` is empty).
    """
    return service.candidates(db, company_id, part_id, limit=limit)


@router.post("/{part_id}/same-as", response_model=PartSameAsRead)
def link_part_same_as(
    part_id: int,
    payload: PartSameAsLinkRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Link this part and ``other_part_id`` as the identical physical item, with a required reason.

    Admin / Manager or the Engineering grant; never an API token (403), a kiosk badge or a badge-only
    session (403); not an MCP tool. Neither grouped: a new group. One grouped: the other joins it
    (``expected_group_version``, 409 when it moved). Refused before anything is written: a deleted or
    another company's part 404, the same part twice 422, an inactive part 409, a part that is not
    manufactured 409, two different customers 409, two parts on a common assembly 409, parts already
    in one group 409, parts in two different groups 409 (unlink one first). Never changes stock, MRP,
    BOM alternates or verification. If the audit rows cannot be saved, nothing is (503).
    """
    _commit(
        db,
        lambda: service.link(
            db,
            part_id,
            payload.other_part_id,
            payload.reason,
            current_user,
            company_id=company_id,
            audit=audit,
            expected_group_version=payload.expected_group_version,
        ),
    )
    return service.group_for_part(db, company_id, part_id)


@router.post("/{part_id}/same-as/unlink", response_model=PartSameAsRead)
def unlink_part_same_as(
    part_id: int,
    payload: PartSameAsUnlinkRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Remove this part from its same-as group, with a required reason.

    Same gate as linking. ``expected_version`` is the group's version (409 when it moved). A deleted
    member can be unlinked. A group left with one member is dissolved. Each removed membership (and a
    dissolved group) leaves an audit row; if they cannot be saved, nothing is (503). 409 when the
    part is in no group.
    """
    _commit(
        db,
        lambda: service.unlink(
            db,
            part_id,
            payload.reason,
            payload.expected_version,
            current_user,
            company_id=company_id,
            audit=audit,
        ),
    )
    return service.group_for_part(db, company_id, part_id)
