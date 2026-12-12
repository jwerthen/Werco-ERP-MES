"""Floor suggestions from the kiosk (PR 5a): ``POST /shop-floor/operations/{operation_id}/change-suggestions``.

PR 8 adds the read: ``GET /shop-floor/my-change-suggestions`` -- the caller's own suggestions and the
office's answers, for the kiosk strip and the crew station's "My jobs" sheet
(``services/part_change_my_suggestions``, a pure read).

PR 5c adds the optional photo: ``POST /shop-floor/operations/{operation_id}/change-suggestions/photo``
stores it (the step-evidence path, same gate), and the suggestion names it as ``photo_document_id``.

The kiosk's door into the part change log. It sits under ``/shop-floor`` so the crew station's
5-minute badge token (``scope="kiosk"``), whose path fence keeps it off ``/part-change-log``, can
reach it; the single-operator ``/kiosk`` session uses it too. Thin: the gate, the link derivation
and the one writer are ``services/part_change_service.record_floor_suggestion``.

Not an MCP tool (``app.mcp.catalog.PART_CHANGE_FLOOR_OPERATIONS``): a suggestion is a person's own
words, and every API token is refused 403 (``API_TOKEN_PART_CHANGE``) before anything is read.
"""

from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user
from app.db.database import get_db
from app.models.part_change import REQUEST_KEY_UNIQUE_INDEX, PartChangeEntry
from app.models.user import User
from app.schemas.part_change import (
    MySuggestionsResponse,
    PartChangeEntryDetail,
    PartChangeFloorPhotoResponse,
    PartChangeFloorSuggestionCreate,
)
from app.services import part_change_my_suggestions as my_suggestions_view
from app.services import part_change_service as service
from app.services.audit_service import AuditService
from app.services.process_sheet_service import MAX_STEP_ATTACHMENT_BYTES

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


PHOTO_AUDIT_DETAIL = "The audit record for this photo could not be saved; nothing was stored. Retry."


@router.post(
    "/operations/{operation_id}/change-suggestions/photo",
    response_model=PartChangeFloorPhotoResponse,
    status_code=201,
)
async def upload_change_suggestion_photo(
    operation_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Upload a photo for a change suggestion on this operation's job, from the kiosk.

    The same people as the suggestion itself (a kiosk session, a badge alone included, or a
    crew-station badge token; every API token 403). An image (JPEG, PNG, WebP, GIF, HEIC) up to 10 MB;
    empty or another type is 400, larger is 413, an operation outside your company 404. The photo is
    stored as a quality record on the work order with a required audit row (503 and nothing stored
    if that fails). Send the returned ``document_id`` as ``photo_document_id`` on the suggestion: only
    the person who uploaded it can attach it, and only to a suggestion from the same job. Not an MCP
    tool.
    """
    content = await file.read(MAX_STEP_ATTACHMENT_BYTES + 1)
    with required_audit(db, PHOTO_AUDIT_DETAIL):
        document = service.store_floor_suggestion_photo(
            db,
            operation_id,
            content=content,
            filename=file.filename,
            content_type=file.content_type,
            user=current_user,
            company_id=company_id,
            audit=audit,
        )
        db.commit()
    return PartChangeFloorPhotoResponse(
        document_id=document.id,
        document_number=document.document_number,
        file_name=document.file_name,
        mime_type=document.mime_type,
        file_size=document.file_size,
    )


@router.get("/my-change-suggestions", response_model=MySuggestionsResponse)
def list_my_change_suggestions(
    limit: int = Query(
        my_suggestions_view.MY_SUGGESTIONS_DEFAULT_LIMIT, ge=1, le=my_suggestions_view.MY_SUGGESTIONS_MAX_LIMIT
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Your own floor suggestions and the office's answers, for the kiosk.

    The person signed in (the ``/kiosk`` session, a badge alone included, or an office session) or the
    crew-station badge just scanned; only that person's own suggestions, in the active company. Open,
    under-review and approved suggestions always; rejected and implemented ones for 30 days after their
    last activity; at most ``limit`` rows (default 20, 1-50), new responses first. ``open_count`` and
    ``new_response_count`` cover the whole window. A response is "new" for 72 hours.

    Never the description or the photo. The response text is left out (``response_text_withheld``)
    for a crew-station badge token minted without a PIN. Reads only: nothing is written. Refused to
    every API token (403); not an MCP tool.
    """
    service.assert_floor_person(current_user)
    return my_suggestions_view.my_suggestions(db, company_id, current_user, limit=limit)
