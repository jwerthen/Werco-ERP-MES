"""One-tap Andon raise and live board, under /shop-floor so kiosk tokens can call it.

Acknowledge / On My Way / Resolve stay on /work-order-blockers (Admin / Manager /
Supervisor). A badge-minted kiosk token cannot reach that router.
"""

from typing import List, Union

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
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


def _include_andon_title(user: User) -> bool:
    """Crew-station badge tokens do not receive blocker titles.

    ``title`` is caller-supplied free text and can carry a customer name or a
    quality finding. Shop-floor hold and resume payloads already omit it for
    ``_token_scope == "kiosk"``. The single-operator kiosk runs on the
    operator's own session and keeps the title, as does the desktop.
    """
    return getattr(user, "_token_scope", None) != "kiosk"


def _andon_call_payload(service: AndonService, blocker: WorkOrderBlocker, *, include_title: bool) -> dict:
    row = service.board_row(blocker)
    row["free_text_withheld"] = not include_title
    payload = jsonable_encoder(AndonCallResponse(**row))
    if not include_title:
        payload.pop("title", None)
    return payload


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
    """Live Andon board: unresolved blockers with escalation tier and elapsed time.

    A badge-minted crew-station token still gets the rows, without ``title``.
    """
    service = AndonService(db)
    include_title = _include_andon_title(current_user)
    rows = [
        _andon_call_payload(service, blocker, include_title=include_title)
        for blocker in service.list_active(company_id=company_id)
    ]
    if include_title:
        return [AndonCallResponse(**row) for row in rows]
    return JSONResponse(content=rows)


@router.post("/andon/raise", response_model=AndonCallResponse)
def raise_andon_call(
    data: AndonRaiseRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
) -> Union[AndonCallResponse, JSONResponse]:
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
            category=data.category.value if data.category is not None else None,
            note=data.note,
        )
        db.commit()
        db.refresh(blocker)
        _broadcast(blocker, "andon_raised", company_id=company_id)
        include_title = _include_andon_title(current_user)
        payload = _andon_call_payload(service, blocker, include_title=include_title)
        if include_title:
            return AndonCallResponse(**payload)
        return JSONResponse(content=payload)
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        status = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status, detail=detail) from exc
    except HTTPException:
        db.rollback()
        raise
