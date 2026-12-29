"""Shop-floor qualification/calibration interlock policy, raw-vs-adjusted labor truth,
and AS9100D Out-of-Tolerance (OOT) gauge impact endpoints (Wave 2 #1).
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.credentials import is_api_token_credential
from app.db.database import get_db
from app.models.company import Company
from app.models.user import User, UserRole
from app.services.audit_service import AuditService
from app.services.shop_floor_interlock_service import (
    compute_labor_integrity_report,
    compute_oot_impact_report,
)

shop_floor_router = APIRouter()
calibration_router = APIRouter()

_POLICY_WRITE_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.QUALITY]


class InterlockPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enforce_qualification_interlock: bool
    enforce_calibration_interlock: bool


@shop_floor_router.get("/interlock-policy")
def get_shop_floor_interlock_policy(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Read the company's shop-floor qualification & calibration hard-interlock policy."""
    company = db.query(Company).filter(Company.id == company_id).first()
    if company is None:
        raise HTTPException(404, "Company not found")
    return {
        "company_id": company.id,
        "enforce_qualification_interlock": bool(company.enforce_qualification_interlock),
        "enforce_calibration_interlock": bool(company.enforce_calibration_interlock),
    }


@shop_floor_router.put("/interlock-policy")
def update_shop_floor_interlock_policy(
    body: InterlockPolicyUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_POLICY_WRITE_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Enable or disable server-side qualification & calibration hard interlocks.

    Interactive Admin/Manager/Quality users only (standing API tokens are refused 403),
    with tamper-evident required audit logging.
    """
    if is_api_token_credential(current_user):
        raise HTTPException(
            403,
            "Shop-floor compliance interlock policy can only be changed by an interactive user, not an API token.",
        )
    company = db.query(Company).filter(Company.id == company_id).first()
    if company is None:
        raise HTTPException(404, "Company not found")

    old_vals = {
        "enforce_qualification_interlock": bool(company.enforce_qualification_interlock),
        "enforce_calibration_interlock": bool(company.enforce_calibration_interlock),
    }
    company.enforce_qualification_interlock = body.enforce_qualification_interlock
    company.enforce_calibration_interlock = body.enforce_calibration_interlock
    new_vals = {
        "enforce_qualification_interlock": bool(company.enforce_qualification_interlock),
        "enforce_calibration_interlock": bool(company.enforce_calibration_interlock),
    }
    if old_vals != new_vals:
        audit.log_required(
            action="UPDATE",
            resource_type="company_interlock_policy",
            resource_id=company.id,
            company_id=company_id,
            description=(
                f"Updated shop-floor interlocks: qualification={new_vals['enforce_qualification_interlock']}, "
                f"calibration={new_vals['enforce_calibration_interlock']}"
            ),
            old_values=old_vals,
            new_values=new_vals,
        )
    db.commit()
    return {"company_id": company.id, **new_vals}


@shop_floor_router.get("/labor-integrity")
def get_raw_vs_adjusted_labor_integrity(
    days: int = Query(default=30, ge=1, le=365),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Compare immutable raw floor punch timestamps against effective adjusted timestamps
    and report scrap-reason coding completeness for calibration & AS9100D review."""
    return compute_labor_integrity_report(db, company_id=company_id, days=days)


@calibration_router.get("/equipment/{equipment_id}/oot-impact")
def get_equipment_oot_impact(
    equipment_id: int,
    window_start: Optional[date] = Query(default=None),
    window_end: Optional[date] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """AS9100D Out-of-Tolerance (OOT) impact query: list every work order, lot, serial,
    and customer touched by this gauge (directly via step records or via station location)
    since its last passing calibration."""
    return compute_oot_impact_report(
        db,
        company_id=company_id,
        equipment_db_id=equipment_id,
        window_start_override=window_start,
        window_end_override=window_end,
    )
