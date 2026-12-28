"""Commercial layer & load-aware due-date promising API endpoints.

Sibling router mounted at /api/v1/fabrication-quotes BEFORE fabrication_quotes.router
so literal /analytics/commercial-summary is never shadowed by /{quote_id}.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.db.database import atomic_transaction, get_db
from app.models.user import User
from app.services import fabrication_quote_commercial_service as comm_service
from app.services import fabrication_quote_service as quote_service
from app.services.audit_service import AuditWriteError
from app.services.fabrication_quote_commercial_service import (
    ComputeQuantityTiersRequest,
    DueDatePromiseRequest,
    SaveCommercialTerms,
)

router = APIRouter()


def _read_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    quote_service.require_access(db, user, company_id)
    return user


def _write_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    quote_service.require_access(db, user, company_id, write=True)
    return user


@router.get("/analytics/commercial-summary")
def get_commercial_summary(
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Return tenant-scoped win/loss analytics, RFQ type mix, and contingent-RFQ load."""
    return comm_service.commercial_analytics_summary(db, company_id)


@router.get("/{quote_id}/commercial")
def get_quote_commercial(
    quote_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    return comm_service.get_commercial(db, company_id, quote_id)


@router.put("/{quote_id}/commercial")
def save_quote_commercial(
    quote_id: int,
    body: SaveCommercialTerms,
    db: Session = Depends(get_db),
    user: User = Depends(_write_user),
    company_id: int = Depends(get_current_company_id),
):
    try:
        with atomic_transaction(db):
            return comm_service.save_commercial(db, company_id, user, quote_id, body)
    except AuditWriteError as exc:
        raise HTTPException(
            503,
            "Commercial terms were not saved because the audit record could not be recorded",
        ) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "A concurrent commercial update conflicted. Reload and retry.") from exc


@router.post("/{quote_id}/due-date-promise")
def compute_due_date_promise(
    quote_id: int,
    body: DueDatePromiseRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Compute realistic load-aware + contingent-RFQ promised due dates and lead-time tiers."""
    return comm_service.compute_live_due_date_promise(db, company_id, quote_id, body)


@router.post("/{quote_id}/quantity-tiers/compute")
def compute_quantity_tiers(
    quote_id: int,
    body: ComputeQuantityTiersRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Evaluate 1..6 quantity break tiers against the saved quote's deterministic engine."""
    return comm_service.compute_quantity_tiers(db, company_id, quote_id, body)
