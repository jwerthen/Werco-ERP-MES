"""One-tap Andon raise and live board, under /shop-floor so kiosk tokens can call it.

Acknowledge / On My Way / Resolve stay on /work-order-blockers (Admin / Manager /
Supervisor). A badge-minted kiosk token cannot reach that router.
"""

from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_audit_service, get_current_company_id, get_current_user
from app.core.realtime import safe_broadcast
from app.core.websocket import broadcast_dashboard_update, broadcast_shop_floor_update, broadcast_work_order_update
from app.db.database import get_db
from app.models.user import User
from app.models.work_order_blocker import WorkOrderBlocker
from app.schemas.andon import AndonCallResponse, AndonRaiseRequest
from app.services.andon_service import AndonService
from app.services.audit_service import AuditService

router = APIRouter()


def _broadcast(blocker: WorkOrderBlocker, event: str, *, company_id: int) -> None:
    payload = {
        "event": event,
        "work_order_id": blocker.work_order_id,
        "operation_id": blocker.operation_id,
        "blocker_id": blocker.id,
        "category": blocker.category,
        "status": blocker.status,
        "escalation_tier": int(blocker.escalation_tier or 0),
    }
    safe_broadcast(broadcast_work_order_update, blocker.work_order_id, payload, company_id=company_id)
    safe_broadcast(broadcast_dashboard_update, payload, company_id=company_id)
    work_center_id = blocker.operation.work_center_id if blocker.operation is not None else None
    if work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            work_center_id,
            payload,
            company_id=company_id,
        )


@router.get("/andon", response_model=List[AndonCallResponse])
def list_andon_calls(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Live Andon board: unresolved blockers with escalation tier and elapsed time."""
    service = AndonService(db)
    return [AndonCallResponse(**service.board_row(blocker)) for blocker in service.list_active(company_id=company_id)]


@router.post("/andon/raise", response_model=AndonCallResponse)
def raise_andon_call(
    data: AndonRaiseRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """One-tap Andon: hold the operation and file or flag an active call."""
    service = AndonService(db)
    try:
        blocker = service.raise_call(
            company_id=company_id,
            user=current_user,
            operation_id=data.operation_id,
            button=data.button,
            raised_via=data.raised_via,
            source=data.source.value if data.source is not None else None,
            audit=audit,
        )
        db.commit()
        db.refresh(blocker)
        _broadcast(blocker, "andon_raised", company_id=company_id)
        return AndonCallResponse(**service.board_row(blocker))
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        status = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status, detail=detail) from exc
    except HTTPException:
        db.rollback()
        raise
