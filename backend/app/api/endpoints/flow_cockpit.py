"""Flow Cockpit: stale-draft triage and late-risk reads, plus bulk cancel/archive."""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user, require_role
from app.api.endpoints.user_workspaces import require_workspace_access
from app.db.database import get_db
from app.models.user import User, UserRole
from app.schemas.flow_cockpit import (
    DEFAULT_STALE_DRAFT_AGE,
    FlowCockpitResponse,
    WorkOrderBulkTriageRequest,
    WorkOrderBulkTriageResponse,
)
from app.services.flow_cockpit_service import bulk_archive_drafts, bulk_cancel_drafts, load_flow_cockpit

router = APIRouter()


@router.get("/flow-cockpit", response_model=FlowCockpitResponse)
def get_flow_cockpit(
    response: Response,
    stale_age: Literal["7", "14", "30", "all"] = Query(
        DEFAULT_STALE_DRAFT_AGE,
        description="Minimum draft age in days. Default 14. `all` lists every live draft.",
    ),
    search: Optional[str] = Query(None, max_length=200),
    customer: Optional[str] = Query(None, max_length=255),
    assembly_part_id: Optional[int] = Query(None, ge=1),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> FlowCockpitResponse:
    """Stale DRAFT work orders, late/at-risk/blocked active jobs, and KPI counts.

    Pure read: never reconciles, never writes. Tenant-scoped. Same workspace gate
    as ``GET /work-orders/browse``.
    """
    require_workspace_access(db, current_user, company_id, "work-orders")
    response.headers["Cache-Control"] = "no-store"
    return load_flow_cockpit(
        db,
        company_id,
        stale_age=stale_age,
        search=search,
        customer=customer,
        assembly_part_id=assembly_part_id,
        skip=skip,
        limit=limit,
    )


@router.post("/bulk-cancel", response_model=WorkOrderBulkTriageResponse)
def bulk_cancel_work_orders(
    payload: WorkOrderBulkTriageRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
) -> WorkOrderBulkTriageResponse:
    """Cancel several DRAFT work orders (status ``cancelled``). Per-item results.

    Same role gate as ``PUT /work-orders/{id}``. One item's failure never undoes
    another's cancel. Not an MCP tool.
    """
    outcome = bulk_cancel_drafts(
        db,
        work_order_ids=payload.work_order_ids,
        company_id=company_id,
        current_user=current_user,
        request=request,
    )
    db.commit()
    return outcome


@router.post("/bulk-archive", response_model=WorkOrderBulkTriageResponse)
def bulk_archive_work_orders(
    payload: WorkOrderBulkTriageRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
) -> WorkOrderBulkTriageResponse:
    """Soft-delete several DRAFT work orders. Same pattern as ``DELETE /work-orders/{id}``.

    Foreign keys and audit logs stay intact. Admin / Manager only. Not an MCP tool.
    """
    outcome = bulk_archive_drafts(
        db,
        work_order_ids=payload.work_order_ids,
        company_id=company_id,
        current_user=current_user,
        request=request,
    )
    db.commit()
    return outcome
