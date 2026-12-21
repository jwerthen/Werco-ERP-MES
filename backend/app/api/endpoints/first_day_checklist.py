"""Read or save the signed-in person's first-day / first-shift checklist."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user
from app.db.database import get_db
from app.models.user import User
from app.schemas.first_day_checklist import FirstDayChecklistResponse, FirstDayChecklistSave
from app.services.audit_service import AuditService
from app.services.first_day_checklist_service import STALE_VERSION_DETAIL, FirstDayChecklistService

router = APIRouter()
shop_floor_router = APIRouter()

AUDIT_FAILED_DETAIL = 'Your checklist could not be saved because its audit record failed; nothing was changed. Retry.'


def _get(db: Session, user: User, company_id: int) -> FirstDayChecklistResponse:
    return FirstDayChecklistService(db, user, company_id).get()


def _save(
    payload: FirstDayChecklistSave,
    db: Session,
    user: User,
    company_id: int,
    audit: AuditService,
) -> FirstDayChecklistResponse:
    try:
        with required_audit(db, AUDIT_FAILED_DETAIL):
            response = FirstDayChecklistService(db, user, company_id).save(payload, audit)
            db.commit()
        return response
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, STALE_VERSION_DETAIL) from exc
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


@router.get('', response_model=FirstDayChecklistResponse)
def get_my_first_day_checklist(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Return the caller's role checklist and saved progress. Never creates a row."""
    return _get(db, user, company_id)


@router.put('', response_model=FirstDayChecklistResponse)
def save_my_first_day_checklist(
    payload: FirstDayChecklistSave,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Replace the caller's completed items and dismissed flag after a version check."""
    return _save(payload, db, user, company_id, audit)


@shop_floor_router.get('/first-shift-checklist', response_model=FirstDayChecklistResponse)
def get_kiosk_first_shift_checklist(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Kiosk alias of GET /first-day-checklist so a badge token can read its own progress.

    Lives under ``/shop-floor`` because kiosk-scoped tokens are path-fenced there.
    """
    return _get(db, user, company_id)


@shop_floor_router.put('/first-shift-checklist', response_model=FirstDayChecklistResponse)
def save_kiosk_first_shift_checklist(
    payload: FirstDayChecklistSave,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Kiosk alias of PUT /first-day-checklist for a badge-scoped operator session."""
    return _save(payload, db, user, company_id, audit)
