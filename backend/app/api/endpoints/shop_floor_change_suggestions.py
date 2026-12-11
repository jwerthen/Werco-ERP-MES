"""Floor suggestions from the kiosk (PR 5a): ``POST /shop-floor/operations/{operation_id}/change-suggestions``.

The kiosk's door into the part change log. It sits under ``/shop-floor`` so the crew station's
5-minute badge token (``scope="kiosk"``), whose path fence keeps it off ``/part-change-log``, can
reach it; the single-operator ``/kiosk`` session uses it too. Thin: the gate, the link derivation
and the one writer are ``services/part_change_service.record_floor_suggestion``.

Not an MCP tool (``app.mcp.catalog.PART_CHANGE_FLOOR_OPERATIONS``): a suggestion is a person's own
words, and every API token is refused 403 (``API_TOKEN_PART_CHANGE``) before anything is read.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user
from app.db.database import get_db
from app.models.part_change import REQUEST_KEY_UNIQUE_INDEX, PartChangeEntry
from app.models.user import User
from app.schemas.part_change import PartChangeEntryDetail, PartChangeFloorSuggestionCreate
from app.services import part_change_service as service
from app.services.audit_service import AuditService

router = APIRouter()


def _is_request_key_collision(exc: IntegrityError) -> bool:
    """The partial unique index on (company_id, request_key): Postgres names it, SQLite names its columns."""
    text = str(getattr(exc, "orig", exc))
    return REQUEST_KEY_UNIQUE_INDEX in text or "part_change_entries.request_key" in text


@router.post(
    "/operations/{operation_id}/change-suggestions",
    response_model=PartChangeEntryDetail,
    status_code=201,
)
def suggest_part_change_from_the_floor(
    operation_id: int,
    payload: PartChangeFloorSuggestionCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Suggest a change to the part this operation's job builds, from the kiosk.

    Any person at the kiosk: the single-operator kiosk session (a badge alone is enough) or a
    crew-station badge token. Send only the words (``description``, optional ``title``); the part,
    work order, unit number, component, BOM line and laser nest are taken from the operation. The
    part is the work order's; on a job with no part (a standalone laser job) the operation's
    component part, and with neither the answer is 409. The BOM line and its find number are
    linked only when exactly one line of the part's BOM carries the operation's component.

    The suggestion is recorded on the part's change log (``source: kiosk``, status ``open``), with
    a required audit row: if it cannot be saved, nothing is (503). The operation, the work order and
    every labor record are left exactly as they were. ``request_key`` makes a retry safe: the same
    person re-sending it from the same job gets the suggestion back with 200 and nothing is written
    twice; a key someone else used, or re-sent with different text, is 409. 404 for an operation
    that is not in your company. Refused to every API token (403); not an MCP tool.
    """

    def replay() -> Optional[PartChangeEntry]:
        return service.replayed_floor_suggestion(db, company_id, current_user, operation_id, payload)

    try:
        with required_audit(db, service.REQUIRED_AUDIT_DETAIL):
            result = service.record_floor_suggestion(
                db, operation_id, payload, current_user, company_id=company_id, audit=audit
            )
            db.commit()
    except IntegrityError as exc:
        db.rollback()
        if payload.request_key and _is_request_key_collision(exc):
            # A concurrent send with the same key won the race: answer as its replay (same person,
            # same job and text) or 409 -- never a second row.
            existing = replay()
            if existing is not None:
                response.status_code = 200
                return service.entry_detail(db, company_id, current_user, existing.id)
        raise HTTPException(status_code=409, detail=service.CONFLICT_DETAIL) from exc
    if not result.created:
        response.status_code = 200
    return service.entry_detail(db, company_id, current_user, result.entry.id)
