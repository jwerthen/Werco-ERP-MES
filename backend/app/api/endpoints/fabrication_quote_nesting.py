"""Additive quote-nesting endpoints: DXF/STEP contour auto-feed and independent
nest validation.

Sibling router mounted at /api/v1/fabrication-quotes. Read-only operations that
enforce company scoping and purchasing:view permissions.
"""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.db.database import get_db
from app.fabrication_quote.nesting import validate_nest_result
from app.fabrication_quote.nesting_autofeed import extract_nest_candidates
from app.models.user import User
from app.services import fabrication_quote_service as service

router = APIRouter()


class ValidateNestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: dict[str, Any]
    result: dict[str, Any]


def _read_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    service.require_access(db, user, company_id)
    return user


@router.get("/{quote_id}/nest-candidates")
def get_nest_candidates(
    quote_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Extract normalized true-shape outlines and holes from attached DXF/STEP files."""
    row = service.get_quote(db, company_id, quote_id)
    files = service.files_for(db, row)
    calc = row.calculation_json or {}
    demand_map: dict[str, int] = {}
    for item in calc.get("demand") or []:
        try:
            qty_dec = Decimal(str(item.get("quantity", "0")))
            if qty_dec > 0 and qty_dec == int(qty_dec):
                demand_map[str(item["part_id"])] = int(qty_dec)
        except Exception:
            continue
    plan_parts = (row.plan_json or {}).get("parts") or []
    return extract_nest_candidates(files, demand_by_part_id=demand_map, plan_parts=plan_parts)


@router.post("/{quote_id}/nest-validate")
def validate_quote_nest(
    quote_id: int,
    body: ValidateNestRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Independently verify any T0 or T1 nest layout against geometry, grain, spacing,
    material, and demand conservation constraints."""
    service.get_quote(db, company_id, quote_id)
    try:
        return validate_nest_result(body.input, body.result)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:300]) from exc
