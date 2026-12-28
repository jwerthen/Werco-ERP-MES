"""Additive RFQ intake triage (L0-L3) and review-gated auto-draft endpoints.

Sibling router under /api/v1/fabrication-quotes. Never mutates approved quotes,
never fabricates shop rates/speeds, and records every auto-draft application as
an audited revision via optimistic concurrency (expected_revision).
"""

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.db.database import atomic_transaction, get_db
from app.fabrication_quote.intake_triage import (
    build_auto_draft_plan,
    evaluate_intake_triage,
)
from app.fabrication_quote.schemas import Positive, QuotePlan, StrictModel
from app.models.user import User
from app.services import fabrication_quote_service as service
from app.services.audit_service import AuditWriteError

router = APIRouter()


class AutoDraftPreviewRequest(StrictModel):
    default_quantity: Positive = Decimal("1")
    include_assumptions: bool = True
    mode: Literal["merge", "replace_unreviewed"] = "merge"


class ApplyAutoDraftRequest(AutoDraftPreviewRequest):
    expected_revision: int = Field(ge=1)


def _read_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    service.require_access(db, user, company_id)
    return user


def _write_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    service.require_access(db, user, company_id, write=True)
    return user


@router.get("/{quote_id}/intake-triage")
def get_intake_triage(
    quote_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Run deterministic L0-L3 RFQ triage, compliance/geometry gate checks,
    exception-first review queue, and customer clarification draft on a quote."""
    row = service.get_quote(db, company_id, quote_id)
    files = service.files_for(db, row)
    plan = QuotePlan.model_validate(row.plan_json)
    calculation = row.calculation_json or service.calculate(plan, files)
    return evaluate_intake_triage(
        files,
        plan,
        quote_title=row.title,
        calculation=calculation,
    )


@router.post("/{quote_id}/auto-draft/preview")
def preview_auto_draft(
    quote_id: int,
    body: AutoDraftPreviewRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Preview a deterministic, review-gated auto-draft without saving changes."""
    row = service.get_quote(db, company_id, quote_id)
    files = service.files_for(db, row)
    current_plan = QuotePlan.model_validate(row.plan_json)
    proposed_plan, added_summary = build_auto_draft_plan(
        current_plan,
        files,
        quote_title=row.title,
        default_quantity=body.default_quantity,
        include_assumptions=body.include_assumptions,
        mode=body.mode,
    )
    calculation = service.calculate(proposed_plan, files)
    triage = evaluate_intake_triage(
        files,
        proposed_plan,
        quote_title=row.title,
        calculation=calculation,
    )
    return {
        "quote_id": row.id,
        "revision": row.revision,
        "added_summary": added_summary,
        "proposed_plan": proposed_plan.model_dump(mode="json"),
        "calculation": calculation,
        "triage": triage,
    }


@router.post("/{quote_id}/auto-draft")
def apply_auto_draft(
    quote_id: int,
    body: ApplyAutoDraftRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_write_user),
    company_id: int = Depends(get_current_company_id),
):
    """Apply deterministic CAD/document candidates onto a draft quote revision.

    Preserves all existing human-reviewed items, records a new immutable
    FabricationQuoteRevision with action='auto_draft', and writes an audit entry.
    """
    try:
        with atomic_transaction(db):
            row = service.get_quote(db, company_id, quote_id)
            files = service.files_for(db, row)
            current_plan = QuotePlan.model_validate(row.plan_json)
            proposed_plan, added_summary = build_auto_draft_plan(
                current_plan,
                files,
                quote_title=row.title,
                default_quantity=body.default_quantity,
                include_assumptions=body.include_assumptions,
                mode=body.mode,
            )
            service._claim(db, row, body.expected_revision, ["draft"])
            row.plan_json = proposed_plan.model_dump(mode="json")
            calculation = service.calculate(proposed_plan, files)
            row.calculation_json = calculation
            note = (
                f"Auto-draft ({added_summary['triage_level']}, mode={body.mode}): "
                f"+{added_summary['parts_added']} parts, "
                f"+{added_summary['operations_added']} operations, "
                f"+{added_summary['assumptions_added']} gate assumptions"
            )
            service._snapshot(db, row, "auto_draft", user, note)
            quote_payload = service.serialize(db, row)
            triage = evaluate_intake_triage(
                files,
                proposed_plan,
                quote_title=row.title,
                calculation=calculation,
            )
            return {
                "quote": quote_payload,
                "added_summary": added_summary,
                "triage": triage,
            }
    except AuditWriteError as exc:
        raise HTTPException(
            503,
            "The auto-draft was not saved because its audit record could not be recorded",
        ) from exc
    except IntegrityError as exc:
        raise HTTPException(
            409,
            "A concurrent change conflicts with this request. Reload and retry.",
        ) from exc
