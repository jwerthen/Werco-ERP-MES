"""Multi-level AS9100D mock recall & typed BOM effectivity endpoints (Wave 2/3 Track #3).

All routes are strictly read-only and tenant-scoped.
"""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.db.database import get_db
from app.models.user import User
from app.services.genealogy_recall_service import (
    audit_bom_effectivity,
    resolve_bom_effectivity,
    run_mock_recall,
)

traceability_router = APIRouter()
bom_router = APIRouter()


@traceability_router.get("/mock-recall")
def run_as_built_mock_recall(
    query_type: Literal["lot", "heat", "serial"] = Query(default="lot"),
    q: str = Query(..., min_length=1, max_length=120),
    direction: Literal["both", "forward", "backward"] = Query(default="both"),
    max_depth: int = Query(default=6, ge=1, le=10),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Run a recursive, tenant-scoped AS9100D mock recall across multi-level as-built
    genealogy, quarantineable stock on hand, shipped customer deliveries, CoCs, NCRs,
    and BOM unplanned-alternate variance."""
    return run_mock_recall(
        db,
        company_id=company_id,
        query_type=query_type,
        query_value=q,
        direction=direction,
        max_depth=max_depth,
    )


@bom_router.get("/part/{part_id}/resolve-effectivity")
def resolve_part_bom_effectivity(
    part_id: int,
    as_of: Optional[date] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Resolve the released BOM effective for a part on a company-local calendar date,
    surfacing any overlapping effectivity conflicts."""
    return resolve_bom_effectivity(db, company_id=company_id, part_id=part_id, as_of_date=as_of)


@bom_router.get("/part/{part_id}/effectivity-audit")
def audit_part_bom_effectivity(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Audit all BOM revisions of a part for AS9100D effectivity overlaps, inverted
    dates, revision coverage gaps, and inactive component references."""
    return audit_bom_effectivity(db, company_id=company_id, part_id=part_id)
