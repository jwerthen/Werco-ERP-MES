"""Active Flow & Dispatch Control endpoints (LUMS COR WLC + ATC/COVERT dispatch).

Sibling router mounted under /api/v1/scheduling. Read endpoints require standard
authenticated tenant access; release and dispatch-apply writes require Supervisor,
Manager, or Admin role and reuse Werco's canonical release & dispatch-order services.
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.realtime import safe_broadcast
from app.core.websocket import broadcast_dashboard_update, broadcast_shop_floor_update, broadcast_work_order_update
from app.db.database import get_db
from app.models.user import User, UserRole
from app.schemas.dispatch import DispatchChangeKind
from app.services import dispatch_service, work_order_release_service
from app.services.audit_service import AuditService
from app.services.workload_control_service import (
    DEFAULT_LOOKAHEAD_K,
    DEFAULT_NORM_DAYS,
    DEFAULT_STARVATION_DAYS,
    DispatchRule,
    build_dispatch_ranking_report,
    build_lums_cor_report,
)

router = APIRouter()

_PLANNER_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR]


class WlcReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_order_ids: List[int] = Field(..., min_length=1, max_length=work_order_release_service.BULK_RELEASE_MAX)


class ApplyDispatchRankingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_center_id: int = Field(..., ge=1)
    rule: DispatchRule = "atc"
    lookahead_k: float = Field(default=DEFAULT_LOOKAHEAD_K, ge=0.5, le=10.0)
    respect_work_order_plan: bool = True
    expected_operation_ids: Optional[List[int]] = None


@router.get("/workload-control")
def get_lums_cor_workload_control(
    norm_days: float = Query(default=DEFAULT_NORM_DAYS, ge=0.5, le=30.0),
    starvation_days: float = Query(default=DEFAULT_STARVATION_DAYS, ge=0.1, le=5.0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Evaluate LUMS COR corrected aggregate workload across active work centers and
    recommend which DRAFT pre-shop pool work orders to release vs. hold."""
    return build_lums_cor_report(
        db,
        company_id,
        norm_days=norm_days,
        starvation_days=starvation_days,
    )


@router.post("/workload-control/release-recommended")
def release_lums_cor_recommended(
    body: WlcReleaseRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Release selected LUMS COR pre-shop pool DRAFT work orders through Werco's
    canonical bulk-release pipeline (savepoint-isolated, audited, realtime broadcasts)."""
    outcome = work_order_release_service.bulk_release_work_orders(
        db,
        work_order_ids=body.work_order_ids,
        company_id=company_id,
        current_user=current_user,
        request=request,
    )
    db.commit()

    for item in outcome.results:
        if item.status == "released":
            safe_broadcast(
                broadcast_work_order_update,
                item.work_order_id,
                {"event": "work_order_released"},
                company_id=company_id,
            )
    if outcome.released_count > 0:
        safe_broadcast(broadcast_dashboard_update, {"event": "work_order_released"}, company_id=company_id)
        for wc_id in outcome.work_order_ids_by_work_center:
            safe_broadcast(
                broadcast_shop_floor_update,
                wc_id,
                {"event": "work_order_released"},
                company_id=company_id,
            )

    return {
        "released_count": outcome.released_count,
        "failed_count": len(outcome.results) - outcome.released_count,
        "results": [
            {
                "work_order_id": r.work_order_id,
                "work_order_number": r.work_order_number,
                "status": r.status,
                "detail": r.detail,
            }
            for r in outcome.results
        ],
    }


@router.get("/dispatch-ranking")
def get_atc_covert_dispatch_ranking(
    work_center_id: Optional[int] = Query(default=None, ge=1),
    rule: DispatchRule = Query(default="atc"),
    lookahead_k: float = Query(default=DEFAULT_LOOKAHEAD_K, ge=0.5, le=10.0),
    respect_work_order_plan: bool = Query(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Rank live queued operations per work center using ATC, COVERT, or EDD and
    simulate weighted tardiness reduction vs. the current dispatch order."""
    return build_dispatch_ranking_report(
        db,
        company_id,
        work_center_id=work_center_id,
        rule=rule,
        lookahead_k=lookahead_k,
        respect_work_order_plan=respect_work_order_plan,
    )


@router.post("/dispatch-ranking/apply")
def apply_atc_covert_dispatch_ranking(
    body: ApplyDispatchRankingRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Apply the computed ATC/COVERT/EDD run_order onto a work center's live queue
    under the canonical dispatch-order advisory lock, with audit & kiosk notice."""
    dispatch_service.acquire_dispatch_order_lock(db, company_id)
    wc = dispatch_service.resolve_active_work_center_or_http(db, company_id, body.work_center_id)
    before = dispatch_service.snapshot_queue_orders(db, company_id, [wc.id])

    report = build_dispatch_ranking_report(
        db,
        company_id,
        work_center_id=wc.id,
        rule=body.rule,
        lookahead_k=body.lookahead_k,
        respect_work_order_plan=body.respect_work_order_plan,
    )
    wc_report = report["work_centers"][0]
    recommended_ids: List[int] = wc_report["recommended_operation_ids"]
    if not recommended_ids:
        raise HTTPException(400, f"Work center {wc.code} has no live queued operations to rank")

    old_order, new_order, _refreshed = dispatch_service.apply_run_order_or_http(
        db,
        company_id,
        wc,
        recommended_ids,
        expected_operation_ids=body.expected_operation_ids,
    )
    changed_wcs = dispatch_service.record_dispatch_change(
        db,
        company_id,
        current_user,
        before,
        DispatchChangeKind.MACHINE_ORDER,
    )
    audit.log(
        action="UPDATE",
        resource_type="work_center_dispatch_order",
        resource_id=wc.id,
        resource_identifier=wc.code,
        description=f"Applied {body.rule.upper()} dispatch ranking to {wc.code} ({len(new_order)} ops)",
        old_values={"operation_ids": old_order},
        new_values={
            "operation_ids": new_order,
            "rule": body.rule,
            "lookahead_k": body.lookahead_k,
            "weighted_tardiness_reduction_pct": wc_report["kpi_comparison"]["weighted_tardiness_reduction_pct"],
        },
    )
    db.commit()
    if changed_wcs:
        dispatch_service.broadcast_dispatch_changes(company_id, changed_wcs)

    return {
        "work_center_id": wc.id,
        "work_center_code": wc.code,
        "rule": body.rule,
        "lookahead_k": body.lookahead_k,
        "old_operation_ids": old_order,
        "applied_operation_ids": new_order,
        "kpi_comparison": wc_report["kpi_comparison"],
    }
